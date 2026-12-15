"""会话存储与租约锁的行为测试

覆盖 SessionStore 的契约（docs/decisions.md §3.5）：状态读写、历史截断、幂等记录、
version（锁版本号）校验、租约过期与并发串行；回合推进、工具调度与幂等编排属于 Engine
的行为，不在本文件断言。并发用例用线程模拟 README「可靠性」里两个 Engine 同时处理
同一会话 / 不同会话的场景。
"""
from __future__ import annotations

import contextlib
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from learnflow.models import Message, Reply, SessionState
from learnflow.session_store import LockLost, SessionStore

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
NOW_SQL = "(julianday('now') - 2440587.5) * 86400.0"


@pytest.fixture
def store(db_path: Path):
    handle = SessionStore(db_path)
    try:
        yield handle
    finally:
        handle.close()


def _msg(role: str, text: str, n: int = 0) -> Message:
    return Message(role=role, text=text, at=T0 + timedelta(seconds=n))


def _reply(text: str = "回复", step: str = "explain", done: bool = False,
           executed: tuple[str, ...] = (), rejected: tuple[str, ...] = ()) -> Reply:
    return Reply(text=text, step=step, done=done,
                 executed_tools=executed, rejected_tools=rejected)


def _fetch(db_path: Path, sql: str, params: tuple = ()) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(sql, params).fetchall()


def _execute(db_path: Path, sql: str, params: tuple = ()) -> None:
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute(sql, params)
        conn.commit()


def _commit(store: SessionStore, state: SessionState, sid: str, *,
            cmid: str | None = None, text: str = "开始", reply_text: str = "讲完了",
            executed: tuple[str, ...] = ("explain",)) -> tuple[Reply, tuple[Message, Message]]:
    """取锁并提交一个成功回合，返回生成的回复与两条历史。"""
    with store.session_lock(sid) as lock:
        messages = (_msg("student", text), _msg("assistant", reply_text, 1))
        reply = _reply(text=reply_text, step=state.step, done=state.done, executed=executed)
        store.commit_turn(state, messages, cmid, reply, lock=lock)
    return reply, messages


# ---------------------------------------------------------------- 基本读写

def test_session_state_roundtrip(store: SessionStore, session_state_factory) -> None:
    state = session_state_factory(
        session_id="s-rt", step="practice", done=False, correct_count=2,
        wrong_count=1, pending_question="q2", asked=("q1", "q2", "q1"),
    )
    store.create_session(state)
    assert store.get_session("s-rt") == state


def test_unknown_session_raises_key_error(store: SessionStore) -> None:
    with pytest.raises(KeyError):
        store.get_session("nope")
    assert store.get_messages("nope") == []
    assert store.get_reply("nope", "cm-1") is None


def test_commit_turn_persists_state_messages_and_reply(
    store: SessionStore, session_state_factory,
) -> None:
    state = session_state_factory(session_id="s-commit")
    store.create_session(state)

    new_state = replace(state, step="practice", correct_count=1, asked=("q1",))
    messages = (_msg("student", "开始", 0), _msg("assistant", "讲完了，来做题。", 1))
    reply = _reply(text="讲完了，来做题。", step="practice", executed=("explain",))

    with store.session_lock("s-commit") as lock:
        store.commit_turn(new_state, messages, "cm-1", reply, lock=lock)

    assert store.get_session("s-commit") == new_state
    assert store.get_messages("s-commit") == list(messages)
    assert store.get_reply("s-commit", "cm-1") == reply


def test_missing_idempotency_record(store: SessionStore, db_path: Path,
                                    session_state_factory) -> None:
    state = session_state_factory(session_id="s-idem")
    store.create_session(state)
    assert store.get_reply("s-idem", "cm-unknown") is None

    # cmid=None 的回合不写幂等记录；同一 ID 仍查不到，turn 表为空。
    _commit(store, state, "s-idem", cmid=None)
    assert store.get_reply("s-idem", "cm-unknown") is None
    assert _fetch(db_path, "SELECT COUNT(*) FROM turn") == [(0,)]


def test_messages_limit_returns_latest_in_order(store: SessionStore,
                                                session_state_factory) -> None:
    state = session_state_factory(session_id="s-limit")
    store.create_session(state)
    for turn in range(3):
        _commit(store, state, "s-limit", cmid=f"cm-{turn}", text=f"第{turn}句")

    all_messages = store.get_messages("s-limit")
    assert len(all_messages) == 6
    assert store.get_messages("s-limit", limit=3) == all_messages[-3:]

    for message in all_messages:
        assert message.at.tzinfo is not None


# ---------------------------------------------------------------- 租约与锁版本号

def test_stale_commit_is_rejected(store: SessionStore, db_path: Path,
                                  session_state_factory) -> None:
    state = session_state_factory(session_id="s-stale")
    store.create_session(state)

    with store.session_lock("s-stale") as lock:
        # 模拟租约过期后被另一进程接管：换 owner、version 前进。
        _execute(db_path,
                 "UPDATE session_locks SET owner='B', version=version+1 WHERE session_id=?",
                 ("s-stale",))
        new_state = replace(state, correct_count=5)
        messages = (_msg("student", "偷跑"), _msg("assistant", "不该落库", 1))
        reply = _reply(text="不该落库")
        with pytest.raises(LockLost):
            store.commit_turn(new_state, messages, "cm-stale", reply, lock=lock)

    assert store.get_session("s-stale") == state
    assert store.get_messages("s-stale") == []
    assert store.get_reply("s-stale", "cm-stale") is None


def test_refresh_after_steal_raises_lock_lost(store: SessionStore,
                                              db_path: Path,
                                              session_state_factory) -> None:
    store.create_session(session_state_factory(session_id="s-steal"))
    with store.session_lock("s-steal") as lock:
        _execute(db_path,
                 "UPDATE session_locks SET owner='B', version=version+1 WHERE session_id=?",
                 ("s-steal",))
        with pytest.raises(LockLost):
            lock.refresh()


def test_refresh_extends_lease_without_changing_version(store: SessionStore,
                                                      db_path: Path,
                                                      session_state_factory) -> None:
    store.create_session(session_state_factory(session_id="s-refresh"))
    with store.session_lock("s-refresh") as lock:
        before = _fetch(db_path,
                        f"SELECT version, lease_until, {NOW_SQL} FROM session_locks "
                        "WHERE session_id=?", ("s-refresh",))[0]
        lock.refresh()
        after = _fetch(db_path,
                       f"SELECT version, lease_until, {NOW_SQL} FROM session_locks "
                       "WHERE session_id=?", ("s-refresh",))[0]
        assert after[0] == before[0] == lock.version
        assert after[1] > after[2]


def test_version_is_monotonic_and_release_clears_owner(store: SessionStore,
                                                     db_path: Path,
                                                     session_state_factory) -> None:
    store.create_session(session_state_factory(session_id="s-version"))
    with store.session_lock("s-version") as first:
        assert first.version == 1
    assert _fetch(db_path, "SELECT owner FROM session_locks WHERE session_id=?",
                  ("s-version",)) == [(None,)]

    with store.session_lock("s-version") as second:
        assert second.version == 2
    assert _fetch(db_path, "SELECT owner FROM session_locks WHERE session_id=?",
                  ("s-version",)) == [(None,)]


def test_lock_timeout_raises_timeout_error(store: SessionStore,
                                           session_state_factory) -> None:
    store.create_session(session_state_factory(session_id="s-timeout"))
    with store.session_lock("s-timeout"):
        with pytest.raises(TimeoutError):
            with store.session_lock("s-timeout", timeout=0.1):
                pass


def test_different_sessions_do_not_block(store: SessionStore,
                                         session_state_factory) -> None:
    store.create_session(session_state_factory(session_id="s-a"))
    store.create_session(session_state_factory(session_id="s-b"))
    with store.session_lock("s-a"):
        started = time.monotonic()
        with store.session_lock("s-b", timeout=1.0):
            pass
        assert time.monotonic() - started < 0.3


def test_expired_lease_can_be_taken_over(db_path: Path, session_state_factory) -> None:
    store_a = SessionStore(db_path, lease_seconds=0.2)
    store_b = SessionStore(db_path, lease_seconds=0.2)
    try:
        store_a.create_session(session_state_factory(session_id="s-crash"))
        context = store_a.session_lock("s-crash")
        lock_a = context.__enter__()
        try:
            # 不释放、不续租，模拟进程崩溃
            time.sleep(0.35)
            with store_b.session_lock("s-crash", timeout=2.0) as lock_b:
                assert lock_b.version == lock_a.version + 1
        finally:
            context.__exit__(None, None, None)
    finally:
        store_a.close()
        store_b.close()


# ---------------------------------------------------------------- 并发（同库、同一个 SessionStore 对象被多个线程共用）

def test_two_threads_same_session_process_one_after_another(
    store: SessionStore, session_state_factory,
) -> None:
    sid = "s-serial"
    store.create_session(session_state_factory(session_id=sid, correct_count=0))

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout=3)
            with store.session_lock(sid) as lock:
                state = store.get_session(sid)
                time.sleep(0.02)
                new_state = replace(state, correct_count=state.correct_count + 1)
                messages = (_msg("student", f"q{index}", 2 * index),
                            _msg("assistant", f"a{index}", 2 * index + 1))
                reply = _reply(text=f"a{index}",
                               executed=("ask_question", "grade_answer"))
                store.commit_turn(new_state, messages, f"cm-{index}", reply, lock=lock)
        # 线程里的断言失败要带回主线程
        except BaseException as err:
            errors.append(err)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert errors == []
    assert store.get_session(sid).correct_count == 2

    messages = store.get_messages(sid)
    assert len(messages) == 4
    assert [m.role for m in messages] == ["student", "assistant"] * 2
    for first, second in zip(messages[::2], messages[1::2]):
        assert first.text.startswith("q")
        assert second.text == "a" + first.text[1:]


def test_different_sessions_commit_concurrently(store: SessionStore,
                                                session_state_factory) -> None:
    store.create_session(session_state_factory(session_id="s-one"))
    store.create_session(session_state_factory(session_id="s-two"))

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def worker(sid: str, index: int) -> None:
        try:
            barrier.wait(timeout=3)
            with store.session_lock(sid) as lock:
                state = store.get_session(sid)
                store.commit_turn(replace(state, correct_count=1),
                                  (_msg("student", f"q{index}"),
                                   _msg("assistant", f"a{index}", 1)),
                                  f"cm-{index}", _reply(text=f"a{index}"), lock=lock)
        except BaseException as err:
            errors.append(err)

    threads = [threading.Thread(target=worker, args=(sid, i))
               for i, sid in enumerate(("s-one", "s-two"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert errors == []
    for sid in ("s-one", "s-two"):
        assert store.get_session(sid).correct_count == 1
        assert len(store.get_messages(sid)) == 2


# ---------------------------------------------------------------- 持久化与生命周期

def test_state_and_idempotency_persist_across_instances(
    db_path: Path, session_state_factory,
) -> None:
    first = SessionStore(db_path)
    try:
        state = session_state_factory(session_id="s-persist")
        first.create_session(state)
        new_state = replace(state, step="practice", asked=("q1",))
        messages = (_msg("student", "开始"), _msg("assistant", "讲完了", 1))
        reply = _reply(text="讲完了", step="practice", executed=("explain",))
        with first.session_lock("s-persist") as lock:
            first.commit_turn(new_state, messages, "cm-persist", reply, lock=lock)
    finally:
        first.close()

    second = SessionStore(db_path)
    try:
        assert second.get_session("s-persist") == new_state
        assert second.get_messages("s-persist") == list(messages)
        assert second.get_reply("s-persist", "cm-persist") == reply
    finally:
        second.close()


def test_lifecycle_and_guard_rails(store: SessionStore, tmp_path: Path,
                                   session_state_factory) -> None:
    store.close()
    # 重复关闭不报错（幂等）
    store.close()

    with pytest.raises(ValueError):
        SessionStore(":memory:")

    state = session_state_factory(session_id="s-guard")
    store.create_session(state)

    other = SessionStore(tmp_path / "other.sqlite")
    try:
        with store.session_lock("s-guard") as lock:
            # 锁凭证来自另一个库
            with pytest.raises(LockLost):
                other.commit_turn(state, (), None, _reply(), lock=lock)
    finally:
        other.close()

    with store.session_lock("s-other") as lock:
        # 锁凭证和要提交的会话不是同一个
        with pytest.raises(ValueError):
            store.commit_turn(state, (), None, _reply(), lock=lock)


def test_no_orphan_rows(store: SessionStore, db_path: Path,
                        session_state_factory) -> None:
    """没有声明外键，用 LEFT JOIN 检查孤儿行（session_id 在会话表里找不到的消息或
    幂等记录）应为 0 行。"""
    state = session_state_factory(session_id="s-orphan")
    store.create_session(state)
    _commit(store, state, "s-orphan", cmid="cm-1")

    with store.session_lock("s-orphan") as lock:
        _execute(db_path,
                 "UPDATE session_locks SET owner='B', version=version+1 WHERE session_id=?",
                 ("s-orphan",))
        with pytest.raises(LockLost):
            store.commit_turn(replace(state, correct_count=9),
                              (_msg("student", "失败回合"),
                               _msg("assistant", "不该落库", 1)),
                              "cm-2", _reply(text="不该落库"), lock=lock)

    for table in ("message", "turn"):
        orphans = _fetch(
            db_path,
            f"SELECT COUNT(*) FROM {table} t "
            "LEFT JOIN session s ON s.session_id = t.session_id "
            "WHERE s.session_id IS NULL",
        )
        assert orphans == [(0,)], table
