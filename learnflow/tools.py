"""模型工具的纯函数实现，以及给引擎用的按名分发入口 execute

工具结果文本的约定：explain 直接返回 lesson.content 原文；ask_question 与
grade_answer 返回 json.dumps(..., ensure_ascii=False) 编码的对象，且都不能泄露正确答案。
出题结果的选项文本自带 "A. "–"D. " 前缀（字母跟着文本走，模型重排也不会错配）；
判分无效时用 {"result": "ignored", "reason": ...} 说明原因。

两条 README 没写死的补充口径，已锁在 tests/test_tools.py：
- 出题轮转：`asked` 只追加、不清空（README 把它定义成「本会话按顺序出过的题」）；
  全部出过后取最后一题的下一题，按课程顺序继续轮转，不会退回并卡在第一题。
- 该课没有题目（`lesson.questions` 为空）：ask_question 回 {"error": "no_questions"}，
  状态不变，也不抛异常。

公开函数签名由 tests/test_contracts.py 守着，改名或改默认值前先改 docs/decisions.md §2。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from .models import Lesson, Question, SessionState

# 选项字母的唯一来源：工具回执、状态块与课程答案校验都从这里取。
CHOICE_LETTERS = "ABCD"
_CHOICES = frozenset(CHOICE_LETTERS)


@dataclass(frozen=True)
class ToolResult:
    """一次工具执行的结果。

    Attributes:
        content: 交回模型的文本；explain 是 lesson.content 原文，其余工具是
            json.dumps(..., ensure_ascii=False) 的 JSON，见模块 docstring。
        state: 工具执行后的新状态；调用方传入的 SessionState 不会被就地修改。
    """

    content: str
    state: SessionState


def explain(state: SessionState, lesson: Lesson) -> ToolResult:
    """返回本课讲解内容，状态不变。"""
    return ToolResult(lesson.content, state)


def ask_question(state: SessionState, lesson: Lesson) -> ToolResult:
    """按课程顺序出本会话还没出过的题，替换掉未答的待答题。

    content 形如 {"id": ..., "prompt": ..., "options": [...]}，
    选项自带 "A. " 前缀，不含 answer。

    Returns:
        待答题换成新题、asked 追加一题的副本；
        该课没有题目时回 {"error": "no_questions"} 且状态不变。
    """
    question = _pick_question(lesson, state.asked)
    if question is None:
        return ToolResult(_json({"error": "no_questions"}), state)
    return ToolResult(
        _json(
            {
                "id": question.id,
                "prompt": question.prompt,
                "options": _labeled_options(question.options),
            }
        ),
        replace(state, pending_question=question.id, asked=(*state.asked, question.id)),
    )


def grade_answer(
    state: SessionState, lesson: Lesson, args: Mapping[str, Any] | None = None
) -> ToolResult:
    """按代码判分，不看模型意见。

    没有待答题、choice 非法、课程答案不是 A–D 时状态不变（待答题保留），content 为 {"result": "ignored", "reason": ...}；
    否则累计对错各一次、清空待答题，content 只有 {"result": "correct"|"wrong"}，不带 reason。
    """
    question = _pending_question(state, lesson)
    if question is None:
        return ToolResult(
            _json({"result": "ignored", "reason": "no_pending_question"}), state
        )
    choice = _choice_from_args(args)
    if choice is None:
        return ToolResult(
            _json({"result": "ignored", "reason": "invalid_choice"}), state
        )
    answer = _normalize_choice(question.answer)
    if answer is None:
        # 课程数据坏了（answer 不是 A–D）：判不了分，不能把学生算错
        return ToolResult(
            _json({"result": "ignored", "reason": "invalid_question_data"}), state
        )
    correct = choice == answer
    return ToolResult(
        _json({"result": "correct" if correct else "wrong"}),
        replace(
            state,
            correct_count=state.correct_count + (1 if correct else 0),
            wrong_count=state.wrong_count + (0 if correct else 1),
            pending_question=None,
        ),
    )


# 只收录签名一致的（state, lesson）；带 args 的由 execute 单独分派
_TOOLS = {
    "explain": explain,
    "ask_question": ask_question,
}


def execute(
    name: str,
    state: SessionState,
    lesson: Lesson,
    args: Mapping[str, Any] | None = None,
) -> ToolResult:
    """按工具名分发；name 只应来自当前步骤白名单。

    它不是模型可见的工具：模型能看到的只有 TOOL_SPECS 里的三个名字，
    越权判定与 {"error": "tool_not_allowed", ...} 回执都在调用本函数之前由引擎完成
    （docs/decisions.md §3.2）。

    Raises:
        KeyError: 未知工具名。
    """
    # 判分还要读 choice，签名比另两个多一个 args，塞不进同一张表
    if name == "grade_answer":
        return grade_answer(state, lesson, args)
    try:
        tool = _TOOLS[name]
    except KeyError:
        raise KeyError(name) from None
    return tool(state, lesson)


def _json(payload: dict[str, Any]) -> str:
    # 题干是中文：交回模型的文本、日志与测试断言都不该看到 \uXXXX
    return json.dumps(payload, ensure_ascii=False)


def _labeled_options(options: tuple[str, ...]) -> list[str]:
    """选项文本自带字母前缀，避免模型重排后字母与文本错配（decisions §3.2）。"""
    return [f"{letter}. {text}" for letter, text in zip(CHOICE_LETTERS, options)]


def _pick_question(lesson: Lesson, asked: tuple[str, ...]) -> Question | None:
    """取课程顺序里第一道没出过的题；全出过时取上次做的题的下一题（轮转）。"""
    questions = lesson.questions
    if not questions:
        return None
    asked_ids = set(asked)
    for question in questions:
        if question.id not in asked_ids:
            return question
    last = asked[-1]
    for index, question in enumerate(questions):
        if question.id == last:
            return questions[(index + 1) % len(questions)]
    # 上次做的题不在本课程（课程被换过的脏数据）时退回第一题
    return questions[0]


def _pending_question(state: SessionState, lesson: Lesson) -> Question | None:
    """待答题；没有待答题，或它在课程里已不存在时返回 None。"""
    if state.pending_question is None:
        return None
    for question in lesson.questions:
        if question.id == state.pending_question:
            return question
    return None


def _choice_from_args(args: Mapping[str, Any] | None) -> str | None:
    """从工具参数里取 choice；args 不是映射或没有 choice 时返回 None。"""
    if not isinstance(args, Mapping):
        return None
    return _normalize_choice(args.get("choice"))


def _normalize_choice(value: Any) -> str | None:
    """去首尾空白、转大写后必须恰好是 A–D；非字符串一律无效。"""
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    return text if text in _CHOICES else None
