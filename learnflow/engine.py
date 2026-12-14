"""学习方式引擎：会话、步骤、工具、存储、并发。

持久化与跨进程互斥委托给 session_store.SessionStore，但两者仍是 Engine 对调用方的
职责。WP0 只冻结结构：公共 API 由评估方直接调用，签名不可改。
分工：WP4 负责 _run_turn 与回合循环，WP5 负责 _session_lock / _replay / _run_llm。
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .clock import Clock
from .llm import LLMClient
from .models import Course, Lesson, LLMResponse, Message, Reply, SessionState
from .modes import Mode
from .session_store import SessionLock, SessionStore


class TurnFailed(Exception):
    """回合失败。

    这句话的状态、历史和工具副作用都不保存；同一个 client_msg_id 不算发送过，可以重试
    （README「可靠性」第 2 条）。
    """


@dataclass(frozen=True)
class TurnRecord:
    """一个成功回合的内存结果，交给 SessionStore.commit_turn 之前的样子。"""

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
        raise NotImplementedError

    def close(self) -> None:
        """关闭底层存储；可重复调用。"""
        raise NotImplementedError

    def start_session(self, student_id: str, lesson_id: str, mode_name: str) -> str:
        """新建一个会话，返回会话 ID，从学习方式的起始步骤开始。

        Raises:
            KeyError: lesson_id 或 mode_name 不存在。
        """
        raise NotImplementedError

    def state(self, session_id: str) -> SessionState:
        """读取会话状态。

        Raises:
            KeyError: 会话不存在。
        """
        raise NotImplementedError

    def history(self, session_id: str) -> list[Message]:
        """按时间顺序返回历史消息。

        Raises:
            KeyError: 会话不存在。
        """
        raise NotImplementedError

    def handle_message(self, session_id: str, text: str,
                       client_msg_id: str | None = None) -> Reply:
        """处理学生的一句话，返回处理完后的回复。

        编排顺序：校验会话 → 拿会话锁 → 幂等回放 → 载入状态与历史 → 跑回合 →
        一次性提交。回合失败抛 TurnFailed 且不提交任何东西。

        Raises:
            KeyError: 会话不存在。
            TurnFailed: 模型调用失败。
        """
        raise NotImplementedError

    def _session_lock(self, session_id: str) -> AbstractContextManager[SessionLock]:
        """打开会话级租约锁，并在每次调模型前续租（WP5）。"""
        raise NotImplementedError

    def _replay(self, session_id: str, client_msg_id: str | None) -> Reply | None:
        """# README「可靠性」第 1 条：同 ID 重复发送直接返回首次 Reply（WP5）。"""
        raise NotImplementedError

    def _run_llm(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]]) -> LLMResponse:
        """调一次模型；任何异常都转成 TurnFailed，保证整轮不落库（WP5）。"""
        raise NotImplementedError

    def _run_turn(self, state: SessionState, history: list[Message],
                  text: str) -> TurnRecord:
        """在内存里跑完一个回合，返回待提交的 TurnRecord；不碰存储（WP4）。"""
        raise NotImplementedError

    def _build_messages(self, state: SessionState, history: list[Message],
                        text: str) -> list[dict[str, Any]]:
        """按 llm.py 的格式组织 messages：system + 最近 5 轮历史 + 当前学生句（WP4）。"""
        raise NotImplementedError

    def _tools_for(self, state: SessionState) -> list[dict[str, Any]]:
        """取当前步骤的白名单工具，按配置顺序从 TOOL_SPECS 取条目（WP4）。"""
        raise NotImplementedError

    def _execute_tool(self, state: SessionState, lesson: Lesson, name: str,
                      args: Mapping[str, Any]) -> tuple[SessionState, str]:
        """执行一个已获准的工具，返回新状态与交回模型的文本（WP4）。"""
        raise NotImplementedError

    def _advance(self, state: SessionState, tool_name: str) -> SessionState:
        """# README「引擎」第 2 条：每个工具执行后按 next 顺序推进，第一条命中生效（WP4）。"""
        raise NotImplementedError
