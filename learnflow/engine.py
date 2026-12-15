"""学习方式引擎：会话、回合循环、工具调度与步骤推进。

模型只决定调用哪个工具和返回什么文本；工具白名单、步骤推进、工具产生的状态变化
与每回合的模型调用上限都由这里控制。回合在内存里完成，成功后再一次性提交；模型
或存储失败时整轮不落库。
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import tools
from .clock import Clock
from .llm import TOOL_SPECS, LLMClient
from .models import Course, Lesson, LLMResponse, Message, Question, Reply, SessionState
from .modes import Mode
from .session_store import LockLost, SessionLock, SessionStore

_HISTORY_MESSAGE_LIMIT = 10
# 应用层历史角色 student/assistant 到模型 messages 角色 user/assistant 的映射。
_ROLE_NAMES = {"student": "user", "assistant": "assistant"}
_SYSTEM_PROMPT = """你是 LearnFlow 的学习辅导老师。
只使用每次调用时提供的工具，工具结果由系统回传，不得编造工具结果；每条工具调用都会收到一条回执，按回执继续。
题目选项已经带有 "A. " 到 "D. " 的前缀；回答或复述选项时必须保持原顺序，不得重排。
调用 grade_answer 时，choice 只填单个字母 A–D，不要附带选项正文。
每次只出一道题；等学生作答后再判分，不要替学生作答。
题目只能来自 ask_question 工具回执：必须原样展示回执里的题干和四个选项，不得自拟、改写、补写或引用回执之外的题目；没有 ask_question 回执时不要出题，也不要在正文里写“下一题”或新题。
调用 ask_question 后，必须在回复里把回执中的题干和四个选项完整展示给学生。
grade_answer 的回执才是判分依据：不得自行宣布对错或给出“正确答案”，回执为 ignored 时不要口头判分。
学生作答后若要出下一题，必须先调用 ask_question，不能只在正文里写下一题。"""


class TurnFailed(Exception):
    """回合失败。

    这句话的状态、历史和工具副作用都不保存；同一个 client_msg_id 不算发送过，可以重试
    （README「可靠性」第 2 条）。
    """


@dataclass(frozen=True)
class TurnRecord:
    """一个成功回合的内存结果，交给 SessionStore.commit_turn 之前的样子。

    Args:
        reply: 本回合的回复，含最终步骤、完成标记和工具调用记录。
        state: 回合结束后的完整会话状态，提交成功后成为持久状态。
        messages: 本回合要追加的历史消息，按学生句、助手回复的顺序排列。
    """

    reply: Reply
    state: SessionState
    messages: tuple[Message, ...]


class Engine:
    """按一种学习方式配置驱动一节课。"""

    def __init__(self, db_path: str | Path, course: Course, modes: dict[str, Mode],
                 llm: LLMClient, clock: Clock, max_tool_rounds: int = 4) -> None:
        """构造引擎。

        Args:
            db_path: 状态库路径；用同一路径新建的引擎能接着用，包括幂等记录。
            course: 课程内容。
            modes: 学习方式名到配置的映射，通常是 {name: load_mode(source)}。
            llm: 模型客户端。
            clock: 历史时间戳的唯一来源。
            max_tool_rounds: 一个回合最多调用模型的次数。

        Raises:
            ValueError: max_tool_rounds < 1，或传入 bool。
        """
        if (
            isinstance(max_tool_rounds, bool)
            or not isinstance(max_tool_rounds, int)
            or max_tool_rounds < 1
        ):
            raise ValueError("max_tool_rounds 必须是大于等于 1 的整数")
        # 校验在打开存储前完成：非法构造不应留下空数据库文件。
        self._course = course
        self._modes = modes
        self._llm = llm
        self._clock = clock
        self._max_tool_rounds = max_tool_rounds
        self._session_store = SessionStore(db_path)

    def close(self) -> None:
        """关闭底层存储；可重复调用。"""
        self._session_store.close()

    def start_session(self, student_id: str, lesson_id: str, mode_name: str) -> str:
        """新建一个会话，返回会话 ID，从学习方式的起始步骤开始。

        Raises:
            KeyError: lesson_id 或 mode_name 不存在。
            ValueError: 课程数据不合法，例如 ID 重复或答案、选项不符合要求。
        """
        # 先课再方式：两个都缺时先报课不存在（docs/decisions.md §3.4）。
        self._course.lesson(lesson_id)
        mode = self._modes[mode_name]
        _validate_course(self._course)
        state = SessionState(
            session_id=uuid.uuid4().hex,
            student_id=student_id,
            lesson_id=lesson_id,
            mode=mode_name,
            step=mode.start,
            done=not mode.steps[mode.start].next,
            correct_count=0,
            wrong_count=0,
            pending_question=None,
            asked=(),
        )
        self._session_store.create_session(state)
        return state.session_id

    def state(self, session_id: str) -> SessionState:
        """读取会话状态。

        Raises:
            KeyError: 会话不存在。
        """
        return self._session_store.get_session(session_id)

    def history(self, session_id: str) -> list[Message]:
        """按时间顺序返回历史消息。

        Raises:
            KeyError: 会话不存在。
        """
        # 存储把「会话不存在」和「会话存在但没有历史」都表现为空列表，这里先分开。
        self._session_store.get_session(session_id)
        return self._session_store.get_messages(session_id)

    def handle_message(self, session_id: str, text: str,
                       client_msg_id: str | None = None) -> Reply:
        """处理学生的一句话，返回处理完后的回复。

        编排顺序：校验会话 → 拿会话锁 → 幂等回放 → 载入状态与历史 → 跑回合 → 一次性提交。
        回合失败抛 TurnFailed 且不提交任何东西。

        Raises:
            KeyError: 会话不存在。
            TurnFailed: 模型调用失败，或会话锁在续租、提交校验时丢失。
        """
        self._session_store.get_session(session_id)
        try:
            with self._session_lock(session_id) as lock:
                replayed = self._lookup_reply(session_id, client_msg_id)
                if replayed is not None:
                    return replayed
                state = self._session_store.get_session(session_id)
                history = self._session_store.get_messages(session_id)
                record = self._run_turn(state, history, text, lock)
                self._session_store.commit_turn(
                    record.state,
                    record.messages,
                    client_msg_id,
                    record.reply,
                    lock=lock,
                )
                return record.reply
        except LockLost as exc:
            # README「可靠性」第 2 条：锁在续租或提交校验时丢失，整轮不落库，ID 不占用。
            raise TurnFailed("会话锁已丢失，本回合不保存") from exc

    def _session_lock(self, session_id: str) -> AbstractContextManager[SessionLock]:
        """打开会话级租约锁；进入 with 时抢锁，退出时按 owner+version 释放。"""
        return self._session_store.session_lock(session_id)

    def _lookup_reply(self, session_id: str,
                      client_msg_id: str | None) -> Reply | None:
        # README「可靠性」第 1 条：同 ID 重复发送直接返回首次 Reply。
        if client_msg_id is None:
            return None
        return self._session_store.get_reply(session_id, client_msg_id)

    def _run_llm(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]]) -> LLMResponse:
        """调一次模型；任何异常都转成 TurnFailed，保证整轮不落库。"""
        try:
            return self._llm.complete(messages, tools)
        except Exception as exc:
            # README「可靠性」第 2 条：模型失败时这句话的所有效果都不保存。
            raise TurnFailed("模型调用失败，本回合不保存") from exc

    def _run_turn(self, state: SessionState, history: list[Message],
                  text: str, lock: SessionLock) -> TurnRecord:
        """在内存里跑完一个回合，返回待提交的 TurnRecord；不碰存储。

        每次调模型前先续租；续租失败抛 LockLost，由调用方转成 TurnFailed。
        """
        started_at = self._clock.now()
        lesson = self._course.lesson(state.lesson_id)
        mode = self._modes[state.mode]
        messages = self._build_messages(state, history, text)
        executed: list[str] = []
        rejected: list[str] = []
        reply_text = ""

        for _ in range(self._max_tool_rounds):
            # 同一回合内工具可能已换步/改计数/改待答题，system 必须每次调用前按当前状态重建。
            messages[0] = self._system_message(state)
            lock.refresh()
            response = self._run_llm(messages, self._tools_for(state))
            reply_text = response.text
            # 模型不再调用工具
            if not response.tool_calls:
                break
            messages.append(_assistant_message(response))
            for call in response.tool_calls:
                step = mode.steps[state.step]
                if call.name not in step.tools:
                    rejected.append(call.name)
                    content = _json(
                        {
                            "error": "tool_not_allowed",
                            "name": call.name,
                            "step": state.step,
                        }
                    )
                else:
                    # README「引擎」第 2 条：执行完立刻推进，后面的调用按新步骤判权限。
                    state, content = self._execute_tool(
                        state, lesson, call.name, call.args
                    )
                    executed.append(call.name)
                    state = self._advance(state, call.name)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": content,
                    }
                )

        done = not mode.steps[state.step].next
        state = replace(state, done=done)
        reply = Reply(
            text=reply_text,
            step=state.step,
            done=done,
            executed_tools=tuple(executed),
            rejected_tools=tuple(rejected),
        )
        return TurnRecord(
            reply=reply,
            state=state,
            messages=(
                Message(role="student", text=text, at=started_at),
                Message(role="assistant", text=reply_text, at=self._clock.now()),
            ),
        )

    def _build_messages(self, state: SessionState, history: list[Message],
                        text: str) -> list[dict[str, Any]]:
        """按 llm.py 的格式组织 messages：带当前状态的 system + 最近 5 轮历史 + 当前学生句。"""
        messages: list[dict[str, Any]] = [self._system_message(state)]
        for message in history[-_HISTORY_MESSAGE_LIMIT:]:
            messages.append(
                {
                    "role": _ROLE_NAMES[message.role],
                    "content": message.text,
                }
            )
        messages.append({"role": "user", "content": text})
        return messages

    def _system_message(self, state: SessionState) -> dict[str, Any]:
        """拼出本次调用的 system 消息：提示词 + 当前状态块。"""
        return {
            "role": "system",
            "content": f"{_SYSTEM_PROMPT}\n\n{self._state_block(state)}",
        }

    def _state_block(self, state: SessionState) -> str:
        """把当前步骤、可用工具、计数与待答题写成给模型看的文本，不含答案。"""
        step = self._modes[state.mode].steps[state.step]
        tools_text = "、".join(step.tools) or "无"
        lines = [
            "【系统提供的当前状态，以此为准】",
            f"步骤：{state.step}（可用工具：{tools_text}）",
            f"本步骤计数：答对 {state.correct_count}，答错 {state.wrong_count}",
        ]
        pending = self._pending_question(state)
        if pending is None:
            lines.append("待答题：无")
        else:
            lines.append(f"待答题：{pending.id}")
            lines.append(f"题干：{pending.prompt}")
            lines.extend(
                f"{letter}. {text}"
                for letter, text in zip(tools.CHOICE_LETTERS, pending.options)
            )
        return "\n".join(lines)

    def _pending_question(self, state: SessionState) -> Question | None:
        """按 id 去本课题库找待答题；没有或不在题库里返回 None。"""
        if state.pending_question is None:
            return None
        lesson = self._course.lesson(state.lesson_id)
        for question in lesson.questions:
            if question.id == state.pending_question:
                return question
        return None

    def _tools_for(self, state: SessionState) -> list[dict[str, Any]]:
        """取当前步骤的白名单工具，按配置顺序从 TOOL_SPECS 取条目。"""
        step = self._modes[state.mode].steps[state.step]
        return [TOOL_SPECS[name] for name in step.tools]

    def _execute_tool(self, state: SessionState, lesson: Lesson, name: str,
                      args: Mapping[str, Any]) -> tuple[SessionState, str]:
        """执行一个已获准的工具，返回新状态与交回模型的文本。"""
        result = tools.execute(name, state, lesson, args)
        return result.state, result.content

    def _advance(self, state: SessionState, tool_name: str) -> SessionState:
        """按 step.next 顺序检查，第一条命中即推进。"""
        mode = self._modes[state.mode]
        step = mode.steps[state.step]
        for rule in step.next:
            if rule.condition == "after_tool":
                matched = rule.value == tool_name
            elif rule.condition in ("correct_count", "wrong_count"):
                # Rule.value 的类型由 condition 决定，静态类型系统不会按名字收窄。
                # modes.py/_parse_rule 已经验证过了，这里只是做防御性检查
                if isinstance(rule.value, bool) or not isinstance(rule.value, int):
                    raise ValueError(
                        f"推进条件 {rule.condition!r} 的值必须是整数: {rule.value!r}"
                    )
                count = (
                    state.correct_count
                    if rule.condition == "correct_count"
                    else state.wrong_count
                )
                matched = count >= rule.value
            else:
                raise ValueError(f"未知的推进条件: {rule.condition!r}")
            if not matched:
                continue
            target = mode.steps[rule.to]
            return replace(
                state,
                step=rule.to,
                done=not target.next,
                correct_count=0,
                wrong_count=0,
                pending_question=None,
            )
        return replace(state, done=not step.next)


def _validate_course(course: Course) -> None:
    """在开课前拦住会让出题或判分永久失真的课程数据。"""
    lesson_ids: set[str] = set()
    for lesson in course.lessons:
        if lesson.id in lesson_ids:
            raise ValueError(f"课程里的课 id 重复：{lesson.id}")
        lesson_ids.add(lesson.id)

        question_ids: set[str] = set()
        for question in lesson.questions:
            if question.id in question_ids:
                raise ValueError(
                    f"课 {lesson.id} 里的题 id 重复：{question.id}"
                )
            question_ids.add(question.id)
            raw_answer = question.answer
            answer = (
                raw_answer.strip().upper()
                if isinstance(raw_answer, str)
                else ""
            )
            if len(answer) != 1 or answer not in tools.CHOICE_LETTERS:
                raise ValueError(
                    f"课 {lesson.id} 的题 {question.id} 答案必须是 A–D"
                )
            options = question.options
            if not isinstance(options, (tuple, list)) or len(options) != 4:
                raise ValueError(
                    f"课 {lesson.id} 的题 {question.id} 选项必须恰好 4 项"
                )
            if any(
                not isinstance(option, str) or not option.strip()
                for option in options
            ):
                raise ValueError(
                    f"课 {lesson.id} 的题 {question.id} 每个选项都必须是非空字符串"
                )


def _assistant_message(response: LLMResponse) -> dict[str, Any]:
    """把模型响应转成下一轮 messages 里的 assistant 条目。"""
    return {
        "role": "assistant",
        "content": response.text,
        "tool_calls": [
            {"id": call.id, "name": call.name, "args": call.args}
            for call in response.tool_calls
        ],
    }


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)
