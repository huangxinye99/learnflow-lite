"""WP5 可靠性：幂等回放、失败回滚、锁续租/丢失与同会话串行。"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from learnflow.engine import Engine, TurnFailed
from learnflow.llm import LLMError, ScriptedLLM
from learnflow.models import LLMResponse, Reply, ToolCall
from learnflow.modes import Mode, load_mode
from learnflow.session_store import LockLost, SessionLock


class GatedLLM:
    """在第 gate_at 次模型调用前卡住，验证「应该等」与「不该被调用」。"""

    def __init__(self, responses: list[LLMResponse | Exception], *,
                 gate_at: int = 1) -> None:
        self._inner = ScriptedLLM(responses)
        self._gate_at = gate_at
        self._entered_count = 0
        self.entered = threading.Event()
        self.release = threading.Event()

    @property
    def calls(self) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
        return self._inner.calls

    def complete(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]]) -> LLMResponse:
        self._entered_count += 1
        if self._entered_count == self._gate_at:
            self.entered.set()
            if not self.release.wait(10):
                raise AssertionError("门控模型 10s 内没有等到放行")
        return self._inner.complete(messages, tools)


class RecordingLLM:
    """把「调用了模型」与锁续租事件记进同一个列表，验证先后顺序。"""

    def __init__(self, events: list[str],
                 responses: list[LLMResponse | Exception]) -> None:
        self._events = events
        self._inner = ScriptedLLM(responses)

    @property
    def calls(self) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
        return self._inner.calls

    def complete(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]]) -> LLMResponse:
        self._events.append("model")
        return self._inner.complete(messages, tools)


class StealingLLM:
    """在模型调用期间把会话锁改成别人的版本，模拟租约被抢。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.session_id = ""
        self.calls = 0

    def complete(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]]) -> LLMResponse:
        self.calls += 1
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE session_locks SET owner = NULL, version = version + 1 "
                "WHERE session_id = ?",
                (self.session_id,),
            )
        return LLMResponse(text="不会提交")


class ExplodingLLM:
    """抛出非 LLMError 的模型异常，确认统一转成 TurnFailed。"""

    def complete(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]]) -> LLMResponse:
        raise RuntimeError("boom")


class DaemonTurn:
    """在后台线程里跑一句话，把 Reply 或异常带回主线程。"""

    def __init__(self, engine: Engine, session_id: str, text: str,
                 client_msg_id: str | None = None) -> None:
        self.reply: Reply | None = None
        self.error: BaseException | None = None
        self.finished = threading.Event()
        self._args = (engine, session_id, text, client_msg_id)
        self._thread = threading.Thread(
            target=self._run, name="learnflow-turn", daemon=True
        )

    def _run(self) -> None:
        engine, session_id, text, client_msg_id = self._args
        try:
            self.reply = engine.handle_message(session_id, text, client_msg_id)
        except BaseException as exc:
            self.error = exc
        finally:
            self.finished.set()

    def start(self) -> "DaemonTurn":
        self._thread.start()
        return self

    def wait(self, timeout: float = 10.0) -> Reply:
        assert self.finished.wait(timeout), f"回合在 {timeout}s 内没有结束"
        if self.error is not None:
            raise self.error
        assert self.reply is not None
        return self.reply


def _chat_modes() -> dict[str, Mode]:
    return {
        "chat": load_mode(
            {"name": "chat", "start": "chat",
             "steps": {"chat": {"tools": [], "next": []}}}
        )
    }


def _text_response(text: str) -> LLMResponse:
    return LLMResponse(text=text)


def _tool_response(call_id: str, name: str, **args: Any) -> LLMResponse:
    return LLMResponse(tool_calls=(ToolCall(call_id, name, dict(args)),))


# ---------------------------------------------------------------- 幂等


def test_duplicate_client_msg_id_replays_first_reply(make_engine) -> None:
    llm = ScriptedLLM([
        _tool_response("c1", "ask_question"),
        _text_response("第一题"),
    ])
    engine = make_engine(llm=llm)
    sid = engine.start_session("s1", "cells", "pretest")

    first = engine.handle_message(sid, "出题", "m-1")
    second = engine.handle_message(sid, "出题", "m-1")

    assert second == first
    assert len(llm.calls) == 2
    assert [m.text for m in engine.history(sid)] == ["出题", "第一题"]
    assert engine.state(sid).pending_question == "cells-q1"


def test_missing_client_msg_id_is_never_replayed(
    course, db_path, fixed_clock
) -> None:
    llm = ScriptedLLM([_text_response("一"), _text_response("二")])
    engine = Engine(
        db_path, course, _chat_modes(), llm, fixed_clock
    )
    sid = engine.start_session("s1", "cells", "chat")

    first = engine.handle_message(sid, "同样的话")
    second = engine.handle_message(sid, "同样的话")

    assert (first.text, second.text) == ("一", "二")
    assert len(llm.calls) == 2
    assert [m.text for m in engine.history(sid)] == [
        "同样的话", "一", "同样的话", "二"
    ]


def test_client_msg_id_is_scoped_to_session(
    course, db_path, fixed_clock
) -> None:
    llm = ScriptedLLM([_text_response("A 的回复"), _text_response("B 的回复")])
    engine = Engine(db_path, course, _chat_modes(), llm, fixed_clock)
    sid_a = engine.start_session("s1", "cells", "chat")
    sid_b = engine.start_session("s2", "cells", "chat")

    first = engine.handle_message(sid_a, "你好", "same-id")
    second = engine.handle_message(sid_b, "你好", "same-id")

    assert (first.text, second.text) == ("A 的回复", "B 的回复")
    assert len(llm.calls) == 2
    assert len(engine.history(sid_a)) == 2
    assert len(engine.history(sid_b)) == 2


def test_idempotency_record_survives_new_engine(
    course, db_path, fixed_clock
) -> None:
    first_llm = ScriptedLLM([_text_response("首次")])
    first = Engine(db_path, course, _chat_modes(), first_llm, fixed_clock)
    sid = first.start_session("s1", "cells", "chat")
    reply = first.handle_message(sid, "你好", "m-1")
    first.close()

    later_llm = ScriptedLLM([])
    reopened = Engine(db_path, course, _chat_modes(), later_llm, fixed_clock)
    replay = reopened.handle_message(sid, "你好", "m-1")

    assert replay == reply
    assert len(later_llm.calls) == 0
    assert len(reopened.history(sid)) == 2


# ---------------------------------------------------------------- 回滚


def test_model_failure_rolls_back_turn_and_id_is_retryable(
    make_engine, modes, db_path
) -> None:
    llm = ScriptedLLM([
        _tool_response("c1", "ask_question"),
        LLMError("模型挂了"),
    ])
    engine = make_engine(llm=llm)
    sid = engine.start_session("s1", "cells", "pretest")

    with pytest.raises(TurnFailed):
        engine.handle_message(sid, "开始", "m-1")

    state = engine.state(sid)
    assert (state.step, state.pending_question, state.asked) == ("pretest", None, ())
    assert (state.correct_count, state.wrong_count) == (0, 0)
    assert engine.history(sid) == []
    assert len(llm.calls) == 2

    retry_llm = ScriptedLLM([
        _tool_response("c2", "ask_question"),
        _text_response("这次好了"),
    ])
    reopened = make_engine(llm=retry_llm, path=db_path)
    reply = reopened.handle_message(sid, "开始", "m-1")

    assert reply.text == "这次好了"
    assert reopened.state(sid).pending_question == "cells-q1"
    assert [m.text for m in reopened.history(sid)] == ["开始", "这次好了"]


def test_non_llm_exception_becomes_turn_failed(
    course, db_path, fixed_clock
) -> None:
    engine = Engine(
        db_path, course, _chat_modes(), ExplodingLLM(), fixed_clock
    )
    sid = engine.start_session("s1", "cells", "chat")
    before = engine.state(sid)

    with pytest.raises(TurnFailed) as exc:
        engine.handle_message(sid, "你好", "m-1")

    assert isinstance(exc.value.__cause__, RuntimeError)
    assert engine.state(sid) == before
    assert engine.history(sid) == []


# ---------------------------------------------------------------- 锁


def test_refresh_runs_before_each_model_call(
    course, modes, db_path, fixed_clock, monkeypatch
) -> None:
    events: list[str] = []
    original_refresh = SessionLock.refresh

    def recording_refresh(lock: SessionLock) -> None:
        events.append("refresh")
        original_refresh(lock)

    monkeypatch.setattr(SessionLock, "refresh", recording_refresh)
    llm = RecordingLLM(events, [
        _tool_response("c1", "ask_question"),
        _text_response("好了"),
    ])
    engine = Engine(
        db_path, course, {"pretest": modes["pretest"]}, llm, fixed_clock
    )
    sid = engine.start_session("s1", "cells", "pretest")

    engine.handle_message(sid, "出题", "m-1")

    assert len(llm.calls) == 2
    assert events == ["refresh", "model", "refresh", "model"]


def test_lock_lost_on_refresh_fails_without_calling_model(
    course, db_path, fixed_clock, monkeypatch
) -> None:
    def failing_refresh(lock: SessionLock) -> None:
        raise LockLost("租约被抢")

    monkeypatch.setattr(SessionLock, "refresh", failing_refresh)
    llm = ScriptedLLM([_text_response("恢复")])
    engine = Engine(db_path, course, _chat_modes(), llm, fixed_clock)
    sid = engine.start_session("s1", "cells", "chat")

    with pytest.raises(TurnFailed):
        engine.handle_message(sid, "你好", "m-1")

    assert len(llm.calls) == 0
    assert engine.history(sid) == []

    monkeypatch.undo()
    reply = engine.handle_message(sid, "你好", "m-1")
    assert reply.text == "恢复"
    assert [m.text for m in engine.history(sid)] == ["你好", "恢复"]


def test_lock_lost_on_commit_rolls_back_turn(
    make_engine, db_path
) -> None:
    llm = StealingLLM(db_path)
    engine = make_engine(llm=llm)
    sid = engine.start_session("s1", "cells", "course")
    llm.session_id = sid
    before = engine.state(sid)

    with pytest.raises(TurnFailed):
        engine.handle_message(sid, "你好", "m-1")

    assert engine.state(sid) == before
    assert engine.history(sid) == []

    retry_llm = ScriptedLLM([
        _tool_response("c1", "explain"),
        _text_response("讲完了"),
    ])
    reopened = make_engine(llm=retry_llm, path=db_path)
    reply = reopened.handle_message(sid, "你好", "m-1")
    assert reply.text == "讲完了"
    assert [m.text for m in reopened.history(sid)] == ["你好", "讲完了"]


# ---------------------------------------------------------------- 并发（线程）


def test_two_engines_same_session_serialize(
    make_engine, db_path
) -> None:
    gated = GatedLLM([
        _tool_response("c1", "explain"),
        _text_response("甲讲完了"),
    ])
    engine_a = make_engine(llm=gated)
    other_llm = ScriptedLLM([
        _tool_response("c2", "ask_question"),
        _text_response("乙的题"),
    ])
    engine_b = make_engine(llm=other_llm, path=db_path)
    sid = engine_a.start_session("s1", "cells", "course")

    turn_a = DaemonTurn(engine_a, sid, "甲").start()
    assert gated.entered.wait(10), "甲没有进入模型调用"

    turn_b = DaemonTurn(engine_b, sid, "乙").start()
    time.sleep(0.3)
    assert not turn_b.finished.is_set(), "乙没等甲，两句话并发写了同一会话"
    assert len(other_llm.calls) == 0

    gated.release.set()
    reply_a = turn_a.wait()
    reply_b = turn_b.wait()

    assert (reply_a.step, reply_a.text) == ("practice", "甲讲完了")
    assert (reply_b.step, reply_b.text) == ("practice", "乙的题")
    assert [(m.role, m.text) for m in engine_a.history(sid)] == [
        ("student", "甲"), ("assistant", "甲讲完了"),
        ("student", "乙"), ("assistant", "乙的题"),
    ]
    state = engine_a.state(sid)
    assert state.step == "practice"
    assert state.asked == ("cells-q1",)


def test_concurrent_same_client_msg_id_processed_once(
    make_engine, db_path
) -> None:
    shared = GatedLLM([
        _tool_response("c1", "ask_question"),
        _text_response("第一题"),
    ])
    engine_a = make_engine(llm=shared)
    engine_b = make_engine(llm=shared, path=db_path)
    sid = engine_a.start_session("s1", "cells", "pretest")

    first = DaemonTurn(engine_a, sid, "出题", "dup").start()
    assert shared.entered.wait(10), "第一句没有进入模型调用"

    second = DaemonTurn(engine_b, sid, "出题", "dup").start()
    time.sleep(0.3)
    assert not second.finished.is_set(), "第二句没有等锁，可能重复处理"
    assert len(shared.calls) == 0

    shared.release.set()
    reply_a = first.wait()
    reply_b = second.wait()

    assert reply_b == reply_a
    assert len(shared.calls) == 2
    assert len(engine_a.history(sid)) == 2


def test_different_sessions_do_not_block(
    make_engine, db_path
) -> None:
    gated = GatedLLM([
        _tool_response("c1", "explain"),
        _text_response("甲讲完了"),
    ])
    engine_a = make_engine(llm=gated)
    engine_b = make_engine(
        llm=ScriptedLLM([_text_response("B 的回复")]), path=db_path
    )
    sid_a = engine_a.start_session("s1", "cells", "course")
    sid_b = engine_b.start_session("s2", "cells", "pretest")

    turn_a = DaemonTurn(engine_a, sid_a, "甲").start()
    assert gated.entered.wait(10), "甲没有进入模型调用"

    try:
        turn_b = DaemonTurn(engine_b, sid_b, "乙").start()
        reply_b = turn_b.wait(5)
        assert reply_b.text == "B 的回复"
        assert not turn_a.finished.is_set(), "甲还在模型调用里，乙不该等"
    finally:
        gated.release.set()

    reply_a = turn_a.wait()
    assert (reply_a.step, reply_a.text) == ("practice", "甲讲完了")
