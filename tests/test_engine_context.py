"""每次调模型前注入的当前状态块（DESIGN §4.3 / NOTES 差异第 7 条）。

覆盖：状态块内容、未知 pending、答案不外泄、同回合换步后刷新、下一轮仍能看到待答题。
"""
from __future__ import annotations

from learnflow.engine import Engine
from learnflow.llm import ScriptedLLM
from learnflow.models import Course, Lesson, LLMResponse, Question, ToolCall


def _text_response(text: str) -> LLMResponse:
    return LLMResponse(text=text)


def _tool_response(call_id: str, name: str, **args: object) -> LLMResponse:
    return LLMResponse(tool_calls=(ToolCall(call_id, name, dict(args)),))


def test_state_block_has_step_tools_counts_and_pending_question(
    make_engine, session_state_factory
) -> None:
    engine = make_engine()
    state = session_state_factory(
        step="practice",
        correct_count=1,
        wrong_count=2,
        pending_question="cells-q1",
    )

    content = engine._system_message(state)["content"]

    assert "步骤：practice" in content
    assert "可用工具：ask_question、grade_answer" in content
    assert "答对 1，答错 2" in content
    assert "待答题：cells-q1" in content
    assert "题干：下列哪种细胞没有细胞核？" in content
    for option in (
        "A. 植物细胞",
        "B. 细菌",
        "C. 动物细胞",
        "D. 真菌细胞",
    ):
        assert option in content


def test_state_block_without_pending_or_unknown_pending_says_none(
    make_engine, session_state_factory
) -> None:
    engine = make_engine()
    for pending in (None, "not-a-question"):
        state = session_state_factory(
            step="practice", pending_question=pending
        )
        content = engine._system_message(state)["content"]
        assert "待答题：无" in content
        assert "题干：" not in content


def test_state_block_never_reads_answer(
    db_path, modes, fixed_clock, session_state_factory
) -> None:
    question = Question("q1", "题干", ("甲", "乙", "丙", "丁"), "SENTINEL-ANSWER")
    lesson = Lesson("cells", "标题", "内容", (question,))
    engine = Engine(
        db_path,
        Course("c", "课", (lesson,)),
        modes,
        ScriptedLLM([]),
        fixed_clock,
    )
    try:
        state = session_state_factory(pending_question="q1")
        block = engine._state_block(state)
    finally:
        engine.close()

    assert "SENTINEL-ANSWER" not in block
    assert "答案" not in block
    assert "answer" not in block.lower()
    for expected in ("A. 甲", "B. 乙", "C. 丙", "D. 丁"):
        assert expected in block


def test_system_message_refreshes_after_step_change(make_engine) -> None:
    llm = ScriptedLLM(
        [_tool_response("c1", "explain"), _text_response("讲完了")]
    )
    engine = make_engine(llm=llm)
    sid = engine.start_session("s1", "cells", "course")

    reply = engine.handle_message(sid, "开始")

    assert reply.step == "practice"
    first_system = llm.calls[0][0][0]["content"]
    second_system = llm.calls[1][0][0]["content"]
    assert "步骤：explain" in first_system
    assert "可用工具：explain" in first_system
    assert "步骤：practice" in second_system
    assert "可用工具：ask_question、grade_answer" in second_system


def test_pending_question_visible_on_next_turn(make_engine) -> None:
    llm = ScriptedLLM(
        [
            _tool_response("c1", "ask_question"),
            _text_response("第一题"),
            _text_response("第二句话的回复"),
        ]
    )
    engine = make_engine(llm=llm)
    sid = engine.start_session("s1", "cells", "pretest")

    engine.handle_message(sid, "出题")
    engine.handle_message(sid, "选 B，为什么")

    system = llm.calls[2][0][0]["content"]
    assert "待答题：cells-q1" in system
    assert "下列哪种细胞没有细胞核？" in system
    assert "B. 细菌" in system
    assert [m.text for m in engine.history(sid)] == [
        "出题",
        "第一题",
        "选 B，为什么",
        "第二句话的回复",
    ]


def test_pending_refreshes_within_turn(make_engine) -> None:
    """同一次返回里 ask_question → grade_answer：下一次调用的 system 要跟上 pending 与计数。"""
    llm = ScriptedLLM(
        [
            _tool_response("c1", "ask_question"),
            _tool_response("c2", "grade_answer", choice="B"),
            _text_response("好了"),
        ]
    )
    engine = make_engine(llm=llm)
    sid = engine.start_session("s1", "cells", "pretest")

    reply = engine.handle_message(sid, "出题并判 B")

    assert reply.executed_tools == ("ask_question", "grade_answer")
    assert "待答题：无" in llm.calls[0][0][0]["content"]
    assert "待答题：cells-q1" in llm.calls[1][0][0]["content"]
    third_system = llm.calls[2][0][0]["content"]
    assert "待答题：无" in third_system
    assert "答对 1，答错 0" in third_system


def test_build_messages_starts_with_state_system(make_engine, session_state_factory) -> None:
    """_build_messages 直接返回可发送消息，首条 system 就是当前状态。"""
    engine = make_engine()
    state = session_state_factory(step="practice", pending_question="cells-q1")
    messages = engine._build_messages(state, [], "现在")
    assert len(messages) == 2
    assert messages[0] == engine._system_message(state)
    assert "待答题：cells-q1" in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "现在"}
