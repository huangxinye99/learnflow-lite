"""跨模块集成测试：只经 Engine 公共 API，串起真实课程、学习方式、工具与存储。

为什么单独一个文件：单模块单测覆盖各自的行为，这里锁住的是两类合流场景——
用 samples 里的真实 course / mode 文件跑完整会话（多轮步骤闭环、终点步骤继续对话、
历史时间戳），以及两个进程共用同一个 db_path 时的同会话串行与同 client_msg_id 去重。
幂等回放、失败回滚、线程并发的端到端用例在 tests/test_engine_reliability.py。

口径来源：README.md「引擎」「可靠性」两节；细节以 docs/decisions.md 为准。
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

from learnflow.clock import Clock
from learnflow.engine import Engine, TurnFailed
from learnflow.llm import LLMError, ScriptedLLM
from learnflow.models import Course, LLMResponse, ToolCall
from learnflow.modes import Mode, load_mode

ROOT = Path(__file__).resolve().parents[1]
HELPER = Path(__file__).with_name("_proc_helper.py")
DEFAULT_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _text_response(text: str) -> LLMResponse:
    return LLMResponse(text=text)


def _tool_response(call_id: str, name: str, **args: Any) -> LLMResponse:
    return LLMResponse(tool_calls=(ToolCall(call_id, name, dict(args)),))


def _chat_config() -> dict[str, Any]:
    """只有终点的学习方式：任何一句话都不需要工具，每轮只调一次模型。

    用它可以单独验证存储、时间戳和跨进程锁，不会和工具/推进逻辑纠缠。
    """
    return {"name": "chat", "start": "chat", "steps": {"chat": {"tools": [], "next": []}}}


def _chat_modes() -> dict[str, Mode]:
    """Engine 要的 {方式名: Mode}；与 _chat_config 分开，写配置文件时用未加载的 dict。"""
    return {"chat": load_mode(_chat_config())}


@pytest.fixture
def new_engine(course: Course, db_path: Path,
               fixed_clock: Clock) -> Iterator[Callable[..., Engine]]:
    """构造 Engine 并在用例结束时关闭；Windows 上不关会锁住 tmp_path 里的库文件。"""
    created: list[Engine] = []

    def make(modes: dict[str, Mode], *, llm: Any = None, path: Path | None = None,
             clock: Clock | None = None, max_tool_rounds: int = 4) -> Engine:
        engine = Engine(
            path or db_path,
            course,
            modes,
            llm if llm is not None else ScriptedLLM([]),
            clock if clock is not None else fixed_clock,
            max_tool_rounds,
        )
        created.append(engine)
        return engine

    yield make

    for engine in created:
        engine.close()


# ---------------------------------------------------------------- 多轮与步骤


def test_course_mode_full_path(new_engine: Callable[..., Engine], modes: dict[str, Mode]) -> None:
    """course 方式从 explain 一路走到 done：步骤、计数、出题记录都要对。"""
    llm = ScriptedLLM([
        _tool_response("c1", "explain"), _text_response("讲完了"),
        _tool_response("c2", "ask_question"), _text_response("第一题"),
        _tool_response("c3", "grade_answer", choice="B"), _text_response("答对了"),
        _tool_response("c4", "ask_question"), _text_response("第二题"),
        _tool_response("c5", "grade_answer", choice="C"), _text_response("又对了"),
        _tool_response("c6", "ask_question"), _text_response("第三题"),
        _tool_response("c7", "grade_answer", choice="A"), _text_response("完成"),
    ])
    engine = new_engine(modes, llm=llm)
    sid = engine.start_session("s1", "cells", "course")

    r1 = engine.handle_message(sid, "开始")
    assert (r1.step, r1.done, r1.executed_tools, r1.text) == (
        "practice", False, ("explain",), "讲完了")

    r2 = engine.handle_message(sid, "出题")
    assert (r2.step, r2.executed_tools) == ("practice", ("ask_question",))
    assert engine.state(sid).pending_question == "cells-q1"

    r3 = engine.handle_message(sid, "B")
    s3 = engine.state(sid)
    assert (r3.step, r3.text) == ("practice", "答对了")
    assert (s3.correct_count, s3.pending_question, s3.asked) == (1, None, ("cells-q1",))

    engine.handle_message(sid, "下一题")  # 出 q2
    r5 = engine.handle_message(sid, "C")
    s5 = engine.state(sid)
    # 进入 review：计数清零、待答题清空；出过的题跨步骤保留（README「三个工具」）
    assert (r5.step, r5.done) == ("review", False)
    assert (s5.correct_count, s5.wrong_count, s5.pending_question) == (0, 0, None)
    assert s5.asked == ("cells-q1", "cells-q2")

    r6 = engine.handle_message(sid, "再来一题")
    assert r6.executed_tools == ("ask_question",)
    assert engine.state(sid).pending_question == "cells-q3"  # q1、q2 出过，不重复

    r7 = engine.handle_message(sid, "A")
    final = engine.state(sid)
    assert (r7.step, r7.done, r7.text) == ("done", True, "完成")
    assert (final.correct_count, final.wrong_count, final.pending_question) == (0, 0, None)
    assert final.asked == ("cells-q1", "cells-q2", "cells-q3")
    assert all(not reply.rejected_tools for reply in (r1, r2, r3, r5, r6, r7))
    assert len(engine.history(sid)) == 14


def test_terminal_step_still_accepts_messages(new_engine: Callable[..., Engine]) -> None:
    """终点步骤照常处理消息，只是没有可用的工具。"""
    llm = ScriptedLLM([_text_response("第一句回复"), _text_response("第二句回复")])
    engine = new_engine(_chat_modes(), llm=llm)
    sid = engine.start_session("s1", "cells", "chat")

    first = engine.handle_message(sid, "你好")
    second = engine.handle_message(sid, "还在吗")

    assert (first.step, first.done) == ("chat", True)
    assert (second.step, second.done) == ("chat", True)
    assert llm.calls[0][1] == []
    assert llm.calls[1][1] == []
    assert [m.text for m in engine.history(sid)] == [
        "你好", "第一句回复", "还在吗", "第二句回复"]


def test_history_interleaves_with_clock_timestamps(
        new_engine: Callable[..., Engine], step_clock: Clock) -> None:
    """历史是「学生, 回复」严格交替；时间全部来自注入 clock 且单调递增。"""
    llm = ScriptedLLM([_text_response("回复一"), _text_response("回复二"), _text_response("回复三")])
    engine = new_engine(_chat_modes(), llm=llm, clock=step_clock)
    sid = engine.start_session("s1", "cells", "chat")

    for text in ("一", "二", "三"):
        engine.handle_message(sid, text)

    history = engine.history(sid)
    assert [m.role for m in history] == ["student", "assistant"] * 3
    assert [m.text for m in history] == ["一", "回复一", "二", "回复二", "三", "回复三"]
    assert history[0].at == DEFAULT_NOW  # 学生时间取开始处理时
    stamps = [m.at for m in history]
    assert all(earlier < later for earlier, later in zip(stamps, stamps[1:]))
    for index in range(0, len(history), 2):
        assert history[index].at < history[index + 1].at


def test_session_usable_after_failed_turn(new_engine: Callable[..., Engine],
                                          modes: dict[str, Mode]) -> None:
    """失败不落库，也不把会话卡住：同一引擎、同一 ID 重试能成功（锁已释放）。"""
    llm = ScriptedLLM([
        _tool_response("c1", "ask_question"), LLMError("挂一次"),
        _tool_response("c2", "ask_question"), _text_response("恢复了"),
    ])
    engine = new_engine(modes, llm=llm)
    sid = engine.start_session("s1", "cells", "pretest")

    with pytest.raises(TurnFailed):
        engine.handle_message(sid, "出题", "m-1")

    reply = engine.handle_message(sid, "出题", "m-1")

    assert reply.text == "恢复了"
    assert engine.state(sid).pending_question == "cells-q1"
    assert [m.text for m in engine.history(sid)] == ["出题", "恢复了"]
    assert len(llm.calls) == 4


# ---------------------------------------------------------------- 并发（进程）


def _run_two_processes(db_path: Path, sid: str, mode_file: Path, marker: Path,
                       cases: list[tuple[str, str]]) -> list[int]:
    """一个 lead 进程 + 一个 follow 进程并发处理同一会话，返回两个退出码。

    follow 等 lead 进入模型调用（写 marker）后才发消息，保证两者真的在争同一把锁；
    因此 lead 的那句一定先提交，历史顺序是确定的。
    """
    processes = [
        subprocess.Popen(
            [sys.executable, str(HELPER), str(db_path), sid, text, client_msg_id,
             "0.4", str(mode_file), str(marker), role],
            cwd=str(ROOT),
        )
        for role, (text, client_msg_id) in zip(("lead", "follow"), cases)
    ]
    try:
        return [process.wait(timeout=20) for process in processes]
    finally:
        # 子进程卡死时不能让测试报错后还留两个进程占着库文件
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def test_two_processes_same_session_keep_both_turns(new_engine: Callable[..., Engine],
                                                    tmp_path: Path, db_path: Path) -> None:
    """两个进程各用自己的 Engine 处理同一会话：都成功，历史不交错、不丢更新。"""
    mode_file = tmp_path / "chat_mode.json"
    mode_file.write_text(json.dumps(_chat_config(), ensure_ascii=False), encoding="utf-8")

    opener = new_engine(_chat_modes())
    sid = opener.start_session("s1", "cells", "chat")
    opener.close()  # 父进程先放手，避免占着库文件

    codes = _run_two_processes(db_path, sid, mode_file, tmp_path / "entered.flag",
                               [("甲", "p-1"), ("乙", "p-2")])
    assert codes == [0, 0], f"子进程退出码 {codes}，失败信息见上方 stderr"

    verify = new_engine(_chat_modes(), path=db_path)
    assert [(m.role, m.text) for m in verify.history(sid)] == [
        ("student", "甲"), ("assistant", "回复-甲"),
        ("student", "乙"), ("assistant", "回复-乙"),
    ]
    assert verify.state(sid).step == "chat"


def test_two_processes_same_client_msg_id_processed_once(new_engine: Callable[..., Engine],
                                                         tmp_path: Path,
                                                         db_path: Path) -> None:
    """两个进程同时带同一个 client_msg_id：只真正处理一次，后到者回放，历史只有一轮。"""
    mode_file = tmp_path / "chat_mode.json"
    mode_file.write_text(json.dumps(_chat_config(), ensure_ascii=False), encoding="utf-8")

    opener = new_engine(_chat_modes())
    sid = opener.start_session("s1", "cells", "chat")
    opener.close()

    codes = _run_two_processes(db_path, sid, mode_file, tmp_path / "entered.flag",
                               [("同一条", "dup-1"), ("同一条", "dup-1")])
    assert codes == [0, 0], f"子进程退出码 {codes}，失败信息见上方 stderr"

    verify = new_engine(_chat_modes(), path=db_path)
    assert [(m.role, m.text) for m in verify.history(sid)] == [
        ("student", "同一条"), ("assistant", "回复-同一条"),
    ]
