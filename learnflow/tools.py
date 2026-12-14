"""模型工具的实现外壳：接口由 WP0 冻结，实现归 WP3。

工具结果文本的约定：explain 直接返回 lesson.content 原文；ask_question 与
grade_answer 返回 json.dumps(..., ensure_ascii=False) 编码的对象，且都不能泄露正确答案。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .models import Lesson, SessionState


@dataclass(frozen=True)
class ToolResult:
    """一次工具执行的结果。"""

    content: str
    state: SessionState


def explain(state: SessionState, lesson: Lesson) -> ToolResult:
    """返回本课讲解内容，状态不变。"""
    raise NotImplementedError


def ask_question(state: SessionState, lesson: Lesson) -> ToolResult:
    """按课程顺序出本会话还没出过的题，替换掉未答的待答题。

    content 形如 {"id": ..., "prompt": ..., "options": [...]}，不含 answer。
    """
    raise NotImplementedError


def grade_answer(state: SessionState, lesson: Lesson,
                 args: Mapping[str, Any] | None = None) -> ToolResult:
    """按代码判分，不看模型意见。

    没有待答题或 choice 非法时状态不变（待答题保留），content 的 result 为 "ignored"；
    否则累计对错各一次、清空待答题，content 只有 {"result": "correct"|"wrong"}。
    """
    raise NotImplementedError


def execute(name: str, state: SessionState, lesson: Lesson,
            args: Mapping[str, Any] | None = None) -> ToolResult:
    """按工具名分发；name 只应来自当前步骤白名单。

    Raises:
        KeyError: 未知工具名。
    """
    raise NotImplementedError
