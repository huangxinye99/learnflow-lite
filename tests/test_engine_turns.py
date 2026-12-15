"""引擎回合循环、工具调度与步骤推进。"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from learnflow.engine import Engine
from learnflow.llm import TOOL_SPECS, ScriptedLLM
from learnflow.models import (
    LLMResponse,
    Message,
    ToolCall,
)
from learnflow.modes import Mode, Rule, Step, load_mode


class ScriptedEngine(Engine):
    """用真实 Engine 跑回合，只把 WP5 的模型调用接缝换成脚本模型。"""

    def __init__(self, db_path, course, modes, llm, clock, max_tool_rounds=4):
        self.llm = llm
        super().__init__(
            db_path, course, modes, llm, clock, max_tool_rounds
        )

    def _run_llm(self, messages, tools):
        return self.llm.complete(messages, tools)


def _engine(course, modes, llm, clock, db_path, max_tool_rounds=4):
    return ScriptedEngine(
        db_path, course, modes, llm, clock, max_tool_rounds
    )


def _mode(name: str, start: str, steps: dict) -> Mode:
    return load_mode({"name": name, "start": start, "steps": steps})


def test_no_tool_response_records_empty_text_and_timestamps(
    course, modes, db_path, step_clock
) -> None:
    llm = ScriptedLLM([LLMResponse(text="")])
    engine = _engine(course, modes, llm, step_clock, db_path)
    sid = engine.start_session("s1", "cells", "course")
    state = engine.state(sid)

    with engine._session_lock(sid) as lock:
        record = engine._run_turn(state, [], "", lock)

    assert record.reply.text == ""
    assert record.reply.step == "explain"
    assert record.reply.done is False
    assert record.reply.executed_tools == ()
    assert record.reply.rejected_tools == ()
    assert record.state == state
    assert len(llm.calls) == 1
    assert llm.calls[0][0][-1] == {"role": "user", "content": ""}
    assert engine.history(sid) == []
    started = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert record.messages == (
        Message("student", "", started),
        Message("assistant", "", started + timedelta(seconds=1)),
    )


def test_explain_transitions_and_next_round_uses_new_tool_whitelist(
    course, modes, db_path, fixed_clock
) -> None:
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="先讲",
                tool_calls=(ToolCall("c1", "explain", {}),),
            ),
            LLMResponse(text="讲完了"),
        ]
    )
    engine = _engine(course, modes, llm, fixed_clock, db_path)
    sid = engine.start_session("s1", "cells", "course")
    state = engine.state(sid)

    with engine._session_lock(sid) as lock:
        record = engine._run_turn(state, [], "开始", lock)

    assert record.reply.text == "讲完了"
    assert record.reply.step == "practice"
    assert record.reply.done is False
    assert record.reply.executed_tools == ("explain",)
    assert record.reply.rejected_tools == ()
    assert record.state.step == "practice"
    assert state.step == "explain"
    assert record.messages[0].text == "开始"
    assert record.messages[1].text == "讲完了"

    assert len(llm.calls) == 2
    first_messages, first_tools = llm.calls[0]
    assert first_messages[0]["role"] == "system"
    assert first_messages[-1] == {"role": "user", "content": "开始"}
    assert first_tools == [TOOL_SPECS["explain"]]

    second_messages, second_tools = llm.calls[1]
    assert [tool["name"] for tool in second_tools] == [
        "ask_question",
        "grade_answer",
    ]
    assert second_tools == [
        TOOL_SPECS["ask_question"],
        TOOL_SPECS["grade_answer"],
    ]
    assistant = second_messages[-2]
    assert assistant == {
        "role": "assistant",
        "content": "先讲",
        "tool_calls": [{"id": "c1", "name": "explain", "args": {}}],
    }
    tool = second_messages[-1]
    assert tool == {
        "role": "tool",
        "tool_call_id": "c1",
        "name": "explain",
        "content": course.lesson("cells").content,
    }


def test_calls_in_one_response_are_checked_at_their_processing_step(
    course, db_path, fixed_clock
) -> None:
    mode = _mode(
        "steps",
        "s0",
        {
            "s0": {
                "tools": ["explain"],
                "next": [{"when": {"after_tool": "explain"}, "to": "s1"}],
            },
            "s1": {
                "tools": ["ask_question"],
                "next": [{"when": {"after_tool": "ask_question"}, "to": "s2"}],
            },
            "s2": {"tools": [], "next": []},
        },
    )
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="工具轮",
                tool_calls=(
                    ToolCall("c1", "explain", {}),
                    ToolCall("c2", "ask_question", {}),
                    ToolCall("c3", "explain", {}),
                ),
            ),
            LLMResponse(text="最终"),
        ]
    )
    engine = _engine(course, {"steps": mode}, llm, fixed_clock, db_path)
    sid = engine.start_session("s1", "cells", "steps")

    with engine._session_lock(sid) as lock:
        record = engine._run_turn(engine.state(sid), [], "开始", lock)

    assert record.reply.text == "最终"
    assert record.reply.step == "s2"
    assert record.reply.done is True
    assert record.reply.executed_tools == ("explain", "ask_question")
    assert record.reply.rejected_tools == ("explain",)
    assert record.state.pending_question is None
    assert len(record.state.asked) == 1

    second_messages, second_tools = llm.calls[1]
    assert second_tools == []
    assert [message["role"] for message in second_messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "tool",
    ]
    assert [message["tool_call_id"] for message in second_messages[-3:]] == [
        "c1",
        "c2",
        "c3",
    ]
    ask = json.loads(second_messages[-2]["content"])
    assert set(ask) == {"id", "prompt", "options"}
    assert "answer" not in ask
    rejected = json.loads(second_messages[-1]["content"])
    assert rejected == {
        "error": "tool_not_allowed",
        "name": "explain",
        "step": "s2",
    }


def test_rejected_tool_does_not_execute_or_advance(
    course, db_path, fixed_clock
) -> None:
    mode = _mode(
        "reject",
        "s0",
        {
            "s0": {
                "tools": ["explain", "grade_answer"],
                "next": [{"when": {"correct_count": 1}, "to": "done"}],
            },
            "done": {"tools": [], "next": []},
        },
    )
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=(ToolCall("c1", "ask_question", {}),),
            ),
            LLMResponse(text="结束"),
        ]
    )
    engine = _engine(course, {"reject": mode}, llm, fixed_clock, db_path)
    sid = engine.start_session("s1", "cells", "reject")
    state = replace(engine.state(sid), correct_count=1)

    with engine._session_lock(sid) as lock:
        record = engine._run_turn(state, [], "开始", lock)

    assert record.reply.step == "s0"
    assert record.reply.done is False
    assert record.reply.executed_tools == ()
    assert record.reply.rejected_tools == ("ask_question",)
    assert record.state.correct_count == 1


def test_executed_tool_without_effect_still_advances(
    course, db_path, fixed_clock
) -> None:
    mode = _mode(
        "effect",
        "s0",
        {
            "s0": {
                "tools": ["grade_answer"],
                "next": [{"when": {"after_tool": "grade_answer"}, "to": "s1"}],
            },
            "s1": {"tools": [], "next": []},
        },
    )
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=(
                    ToolCall("g1", "grade_answer", {"choice": "A"}),
                ),
            ),
            LLMResponse(text="没有了"),
        ]
    )
    engine = _engine(course, {"effect": mode}, llm, fixed_clock, db_path)
    sid = engine.start_session("s1", "cells", "effect")

    with engine._session_lock(sid) as lock:
        record = engine._run_turn(engine.state(sid), [], "我选 A", lock)

    assert record.reply.executed_tools == ("grade_answer",)
    assert record.reply.step == "s1"
    assert record.reply.done is True
    content = json.loads(llm.calls[1][0][-1]["content"])
    assert content["result"] == "ignored"
    assert record.state.correct_count == 0
    assert record.state.wrong_count == 0


def test_advance_uses_first_matching_rule_and_clears_step_state(
    course, db_path, fixed_clock
) -> None:
    mode = _mode(
        "rules",
        "s0",
        {
            "s0": {
                "tools": ["explain", "grade_answer"],
                "next": [
                    {"when": {"after_tool": "explain"}, "to": "s1"},
                    {"when": {"correct_count": 2}, "to": "s2"},
                ],
            },
            "s1": {"tools": ["ask_question"], "next": []},
            "s2": {"tools": [], "next": []},
        },
    )
    engine = _engine(course, {"rules": mode}, ScriptedLLM([]), fixed_clock, db_path)
    sid = engine.start_session("s1", "cells", "rules")
    state = replace(
        engine.state(sid),
        correct_count=3,
        wrong_count=1,
        pending_question="q1",
        asked=("q1",),
    )

    moved = engine._advance(state, "explain")
    assert moved.step == "s1"
    assert moved.correct_count == 0
    assert moved.wrong_count == 0
    assert moved.pending_question is None
    assert moved.asked == ("q1",)
    assert moved.done is True

    moved = engine._advance(state, "grade_answer")
    assert moved.step == "s2"
    assert moved.correct_count == 0
    assert moved.wrong_count == 0
    assert moved.pending_question is None
    assert moved.asked == ("q1",)
    assert moved.done is True

    stayed = engine._advance(replace(state, correct_count=0), "grade_answer")
    assert stayed.step == "s0"
    assert stayed.correct_count == 0
    assert stayed.pending_question == "q1"
    assert stayed.done is False


def test_self_loop_clears_counts_and_pending_question(
    course, db_path, fixed_clock
) -> None:
    mode = Mode(
        "loop",
        "s",
        {"s": Step("s", ("explain",), (Rule("after_tool", "explain", "s"),))},
    )
    engine = _engine(course, {"loop": mode}, ScriptedLLM([]), fixed_clock, db_path)
    sid = engine.start_session("s1", "cells", "loop")
    state = replace(
        engine.state(sid),
        correct_count=1,
        wrong_count=1,
        pending_question="q1",
        asked=("q1",),
    )

    moved = engine._advance(state, "explain")

    assert moved.step == "s"
    assert moved.correct_count == 0
    assert moved.wrong_count == 0
    assert moved.pending_question is None
    assert moved.asked == ("q1",)
    assert moved.done is False


def test_wrong_count_threshold_moves_and_clears_step_state(
    course, db_path, fixed_clock
) -> None:
    mode = _mode(
        "wrong",
        "s0",
        {
            "s0": {
                "tools": ["grade_answer"],
                "next": [{"when": {"wrong_count": 2}, "to": "s1"}],
            },
            "s1": {"tools": [], "next": []},
        },
    )
    engine = _engine(course, {"wrong": mode}, ScriptedLLM([]), fixed_clock, db_path)
    sid = engine.start_session("s1", "cells", "wrong")
    state = replace(
        engine.state(sid),
        correct_count=1,
        wrong_count=3,
        pending_question="q1",
        asked=("q1",),
    )

    moved = engine._advance(state, "grade_answer")

    assert moved.step == "s1"
    assert moved.correct_count == 0
    assert moved.wrong_count == 0
    assert moved.pending_question is None
    assert moved.asked == ("q1",)
    assert moved.done is True


def test_max_rounds_counts_model_calls_not_tool_calls(
    course, db_path, fixed_clock
) -> None:
    mode = _mode(
        "tools",
        "s",
        {"s": {"tools": ["explain", "ask_question"], "next": []}},
    )
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="r1",
                tool_calls=(
                    ToolCall("c1", "explain", {}),
                    ToolCall("c2", "ask_question", {}),
                ),
            ),
            LLMResponse(text="r2"),
        ]
    )
    engine = _engine(
        course, {"tools": mode}, llm, fixed_clock, db_path, max_tool_rounds=2
    )
    sid = engine.start_session("s1", "cells", "tools")

    with engine._session_lock(sid) as lock:
        record = engine._run_turn(engine.state(sid), [], "开始", lock)

    assert len(llm.calls) == 2
    assert record.reply.text == "r2"
    assert record.reply.executed_tools == ("explain", "ask_question")


def test_final_response_tools_run_but_no_extra_model_call(
    course, db_path, fixed_clock
) -> None:
    mode = _mode(
        "tools",
        "s",
        {"s": {"tools": ["explain"], "next": []}},
    )
    llm = ScriptedLLM(
        [
            LLMResponse(
                text="r1",
                tool_calls=(ToolCall("c1", "explain", {}),),
            ),
            LLMResponse(
                text="r2",
                tool_calls=(ToolCall("c2", "explain", {}),),
            ),
        ]
    )
    engine = _engine(
        course, {"tools": mode}, llm, fixed_clock, db_path, max_tool_rounds=2
    )
    sid = engine.start_session("s1", "cells", "tools")

    with engine._session_lock(sid) as lock:
        record = engine._run_turn(engine.state(sid), [], "开始", lock)

    assert len(llm.calls) == 2
    assert record.reply.text == "r2"
    assert record.reply.executed_tools == ("explain", "explain")


def test_build_messages_keeps_last_five_rounds_and_current_text(
    course, modes, db_path, fixed_clock, session_state_factory
) -> None:
    engine = _engine(
        course, modes, ScriptedLLM([]), fixed_clock, db_path
    )
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    history = []
    for index in range(6):
        history.append(Message("student", f"u{index}", at))
        history.append(Message("assistant", f"a{index}", at))

    messages = engine._build_messages(
        session_state_factory(step="explain"), history, "现在"
    )

    assert len(messages) == 12
    assert messages[0]["role"] == "system"
    system = messages[0]["content"]
    assert "A." in system
    assert "D." in system
    assert "顺序" in system
    assert "重排" in system
    assert "每次调用" in system
    assert "grade_answer" in system
    assert "choice" in system
    assert "不要替学生作答" in system
    assert messages[1:-1] == [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "u3"},
        {"role": "assistant", "content": "a3"},
        {"role": "user", "content": "u4"},
        {"role": "assistant", "content": "a4"},
        {"role": "user", "content": "u5"},
        {"role": "assistant", "content": "a5"},
    ]
    assert messages[-1] == {"role": "user", "content": "现在"}
