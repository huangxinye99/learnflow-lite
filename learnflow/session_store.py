"""用 SQLite 存会话状态、对话历史、幂等记录，并提供按会话互斥的租约锁

这个文件做三件事：
- 一次写完一份状态：一个回合的状态、两条历史消息、幂等记录（同一个
  client_msg_id 第一次处理的回复；再发同样的 ID 就直接返回它，不重复处理）放在
  同一个事务里提交；调模型不能放进这个事务，否则一个会话等模型时会把别的会话也
  挡住（README「可靠性」最后一条）。
- 锁就是数据库里的一行：记着谁拿着、第几次拿到（代码里叫 version，每拿一次加 1）、
  什么时候到期。提交时在同一事务里核对持有者和 version 都没变，变了就整轮不保存
  （LockLost）；租约的到期时间一律用数据库自己的当前时间算，不读注入的 clock。
  锁和状态必须一起提交，所以放在同一个类里。
- 没有声明外键：SQLite 的外键要每个新连接自己打开（默认关闭），只能管本类打开的
  连接，挡不住别的工具直接写库；孤儿行（消息或幂等记录指向不存在的会话）由
  commit_turn 先查会话行和 tests/test_session_store.py 的用例守住。

这些行为都写在 tests/test_session_store.py 里；公共签名由 tests/test_contracts.py
守着，改名或改默认值前先改 docs/decisions.md §2。
"""
from __future__ import annotations

import json
import random
import sqlite3
import time
import uuid
from contextlib import AbstractContextManager
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .models import Message, Reply, SessionState

LEASE_SECONDS: float = 120.0
"""租约时长。必须大于单次模型调用超时（QwenLLM 默认 60 秒），否则模型还没返回锁已过期。"""

POLL_SECONDS: float = 0.05
"""抢锁失败后的重试间隔（秒）。

SQLite 本地文件没有跨进程的阻塞等待/通知，只能「试一次、睡一会儿再试」。
同一会话的等待者多时会反复做无效 UPDATE；Lite 假设单机低并发，可接受。
"""

BUSY_TIMEOUT_SECONDS: float = 5.0
"""只对本次连接有效的 busy_timeout：别的连接正在写库时，本连接最多等这么久（秒）才报错。"""

# 数据库自己的当前时间，换算成从 1970-01-01 UTC 起算的秒数（带小数）。
# 判断租约是否过期只认它，不用进程时间，也不用注入的 clock：
# FixedClock 固定在某个时刻，会让租约永远不过期。
_DB_NOW = "(julianday('now') - 2440587.5) * 86400.0"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS session (
    session_id       TEXT PRIMARY KEY,
    student_id       TEXT NOT NULL,
    lesson_id        TEXT NOT NULL,
    mode             TEXT NOT NULL,
    step             TEXT NOT NULL,
    done             INTEGER NOT NULL,
    correct_count    INTEGER NOT NULL,
    wrong_count      INTEGER NOT NULL,
    pending_question TEXT,
    asked            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS message (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role       TEXT NOT NULL,
    text       TEXT NOT NULL,
    at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_message_session ON message(session_id, id);

CREATE TABLE IF NOT EXISTS turn (
    session_id     TEXT NOT NULL,
    client_msg_id  TEXT NOT NULL,
    reply_text     TEXT NOT NULL,
    reply_step     TEXT NOT NULL,
    reply_done     INTEGER NOT NULL,
    executed_tools TEXT NOT NULL,
    rejected_tools TEXT NOT NULL,
    PRIMARY KEY (session_id, client_msg_id)
);

CREATE TABLE IF NOT EXISTS session_locks (
    session_id  TEXT PRIMARY KEY,
    owner       TEXT,
    version     INTEGER NOT NULL DEFAULT 0,
    lease_until REAL
);
"""


class LockLost(RuntimeError):
    """锁已被其他进程抢走。

    refresh() 或 commit_turn() 核对锁版本号发现不符时抛；
    Engine 转成 TurnFailed，整轮不落库，同一个 client_msg_id 可以重试。
    """


class SessionLock:
    """会话租约锁的锁凭证。只持元数据，不持有连接。"""

    def __init__(self, path: Path, session_id: str, owner: str, version: int,
                 lease_seconds: float) -> None:
        """构造一把锁的凭证。

        Args:
            path: 数据库文件路径，续期/释放时临时开连接用。
            session_id: 这把锁属于哪个会话。
            owner: 持有者的随机令牌，每次取锁新生成。
            version: 版本号，每拿到一次锁加 1。
            lease_seconds: 续期时把到期时间往后推多少秒。
        """
        self._db_path = path
        self._session_id = session_id
        self._owner = owner
        self._version = version
        self._lease_seconds = lease_seconds
        self._released = False

    @property
    def version(self) -> int:
        """锁的递增版本号（每拿一次加 1）；提交时用它证明仍持有同一把锁。"""
        return self._version

    def refresh(self) -> None:
        """把租约续到 now + lease_seconds；续约不改变 version（锁版本号）。

        Raises:
            LockLost: 租约已被其他进程抢走。
        """
        if self._released:
            raise LockLost(f"锁已释放：{self._session_id}")
        conn = _connect(self._db_path)
        try:
            updated = conn.execute(
                "UPDATE session_locks SET lease_until = " + _DB_NOW + " + ? "
                "WHERE session_id = ? AND owner = ? AND version = ?",
                (self._lease_seconds, self._session_id, self._owner, self._version),
            )
            if updated.rowcount == 0:
                raise LockLost(f"锁已被抢走：{self._session_id}")
        finally:
            conn.close()

    def _release(self) -> None:
        """按 owner+version 释放；失败可忽略——租约到期会自愈。"""
        if self._released:
            return
        self._released = True
        try:
            conn = _connect(self._db_path)
            try:
                conn.execute(
                    "UPDATE session_locks SET owner = NULL "
                    "WHERE session_id = ? AND owner = ? AND version = ?",
                    (self._session_id, self._owner, self._version),
                )
            finally:
                conn.close()
        except sqlite3.Error:
            pass


class SessionStore:
    """会话状态的持久化与租约锁。

    类里不长期保存数据库连接，每个操作临时连接数据库，用完就关，
    所以同一个 SessionStore 对象能被多个线程同时使用。
    跨进程靠数据库里的锁行互斥：每个进程各建自己的 SessionStore 指向同一个库文件。
    SQLite 的锁是本地文件锁，多台机器共用一个 SQLite 文件不在支持范围内。
    """

    def __init__(self, path: str | Path, *, lease_seconds: float = LEASE_SECONDS) -> None:
        """打开（必要时创建）db_path 指向的库。

        Args:
            path: SQLite 文件路径；父目录不存在时创建。不支持 ":memory:"：
                内存库只在当前连接里看得见，跨线程/跨进程共享不了。
            lease_seconds: 租约时长；测试可缩短。过期判定用数据库时间，不读注入 clock。

        Raises:
            ValueError: path 是 ":memory:"，跨连接/跨进程无法共享。
        """
        self._db_path = Path(path)
        if str(self._db_path) == ":memory:":
            raise ValueError("SessionStore 不支持 ':memory:'：跨连接/跨进程无法共享")
        self._lease_seconds = lease_seconds
        self._db_path.parent.mkdir(parents=True, exist_ok=True)

        conn = _connect(self._db_path)
        try:
            # 开启 SQLite 的 WAL 模式，读不阻塞写、写不阻塞读。
            # 之后新开的连接自动沿用，不用每次重新设置。
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)
        finally:
            conn.close()

    # ------------------------------------------------------------ 生命周期

    def close(self) -> None:
        """不作任何操作，只为和创建成对出现；可重复调用。"""

    # ------------------------------------------------------------ 会话与历史

    def create_session(self, state: SessionState) -> None:
        """写入一个新会话的初始状态。

        Args:
            state: 起始状态；同一 session_id 重复写入由主键约束拒绝。
        """
        conn = _connect(self._db_path)
        try:
            conn.execute(
                "INSERT INTO session (session_id, student_id, lesson_id, mode, step, "
                "done, correct_count, wrong_count, pending_question, asked) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                _session_params(state),
            )
        finally:
            conn.close()

    def get_session(self, session_id: str) -> SessionState:
        """读取会话状态。

        Args:
            session_id: 会话 ID。

        Raises:
            KeyError: 会话不存在。
        """
        conn = _connect(self._db_path)
        try:
            row = conn.execute(
                "SELECT session_id, student_id, lesson_id, mode, step, done, "
                "correct_count, wrong_count, pending_question, asked "
                "FROM session WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise KeyError(session_id)
        return _session_from_row(row)

    def commit_turn(self, state: SessionState, messages: Sequence[Message],
                    client_msg_id: str | None, reply: Reply, *,
                    lock: SessionLock) -> None:
        """原子提交一个成功回合：

        在同一个事务里先核对锁凭证，再写入状态、历史与幂等记录；
        核对不通过就整轮不落库。

        Args:
            state: 回合结束后的会话状态。
            messages: 本回合追加的历史消息，按顺序（学生、回复）。
            client_msg_id: 幂等 ID；None 表示这句没带 ID，不写幂等记录。
            reply: 首次处理的回复，重发同一 ID 时原样返回。
            lock: session_lock() 拿到的锁凭证；version 不符说明锁已被抢走。

        Raises:
            LockLost: version 已过期，整轮不落库。
        """
        self._validate_lock_handle(state.session_id, lock)
        conn = _connect(self._db_path)
        try:
            # 提交是唯一写库点：任何异常都整轮回滚，不留半截历史（README「可靠性」第 2 条）。
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_lock_held(conn, lock)
                updated = conn.execute(
                    "UPDATE session SET student_id = ?, lesson_id = ?, mode = ?, "
                    "step = ?, done = ?, correct_count = ?, wrong_count = ?, "
                    "pending_question = ?, asked = ? WHERE session_id = ?",
                    (*_session_params(state)[1:], state.session_id),
                )
                # session_id 是主键，rowcount == 0 说明对应会话不存在。
                if updated.rowcount == 0:
                    raise KeyError(state.session_id)
                conn.executemany(
                    "INSERT INTO message (session_id, role, text, at) "
                    "VALUES (?, ?, ?, ?)",
                    [(state.session_id, message.role, message.text,
                      message.at.isoformat()) for message in messages],
                )
                if client_msg_id is not None:
                    conn.execute(
                        "INSERT INTO turn (session_id, client_msg_id, reply_text, "
                        "reply_step, reply_done, executed_tools, rejected_tools) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (state.session_id, client_msg_id, reply.text, reply.step,
                         1 if reply.done else 0,
                         json.dumps(list(reply.executed_tools), ensure_ascii=False),
                         json.dumps(list(reply.rejected_tools), ensure_ascii=False)),
                    )
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def get_messages(self, session_id: str, limit: int | None = None) -> list[Message]:
        """按时间顺序返回历史消息；limit 给定时只返回最新 limit 条。

        Args:
            session_id: 会话 ID。
            limit: 最多返回多少条；None 表示不限。

        Returns:
            按写入顺序排列的消息；会话没有历史时返回空列表。
        """
        if limit is not None and limit <= 0:
            return []
        conn = _connect(self._db_path)
        try:
            if limit is None:
                rows = conn.execute(
                    "SELECT role, text, at FROM message WHERE session_id = ? "
                    "ORDER BY id",
                    (session_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT role, text, at FROM message WHERE session_id = ? "
                    "ORDER BY id DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
                rows.reverse()
        finally:
            conn.close()
        return [_message_from_row(row) for row in rows]

    def get_reply(self, session_id: str, client_msg_id: str) -> Reply | None:
        """查这个会话里该幂等 ID 首次处理的回复；没有则返回 None。

        Args:
            session_id: 会话 ID。
            client_msg_id: 幂等 ID，只在同一会话内有效。

        Returns:
            首次成功提交的 Reply；没有记录时返回 None。
        """
        # README「可靠性」第 1 条：同 ID 重发直接返回首次 Reply，不再调模型。
        conn = _connect(self._db_path)
        try:
            row = conn.execute(
                "SELECT reply_text, reply_step, reply_done, executed_tools, "
                "rejected_tools FROM turn WHERE session_id = ? AND client_msg_id = ?",
                (session_id, client_msg_id),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return Reply(
            text=row["reply_text"],
            step=row["reply_step"],
            done=bool(row["reply_done"]),
            executed_tools=tuple(_loads_list(row["executed_tools"])),
            rejected_tools=tuple(_loads_list(row["rejected_tools"])),
        )

    # ------------------------------------------------------------ 租约锁

    def session_lock(self, session_id: str, *,
                     timeout: float | None = None) -> AbstractContextManager[SessionLock]:
        """获取会话级租约锁，获取不到就等待。

        Args:
            session_id: 会话 ID，锁的粒度。
            timeout: 最长等待秒数；None 表示一直等（README「可靠性」要求后者）。

        Returns:
            带 version 的锁凭证；离开 with 时按 owner+version 释放。

        Raises:
            TimeoutError: 超过 timeout 仍未拿到锁。
        """
        # README「可靠性」第 4 条：同一会话串行、不同会话互不等待；锁在库里，
        # 进程内存里不存任何并发状态。
        return _LockContext(self, session_id, timeout)

    def _acquire(self, session_id: str, timeout: float | None) -> SessionLock:
        """单语句 UPDATE 抢锁；失败就退避重试，直到超时或无期限等待。"""
        deadline = None if timeout is None else time.monotonic() + max(timeout, 0.0)
        owner = uuid.uuid4().hex
        while True:
            conn = _connect(self._db_path)
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO session_locks "
                    "(session_id, owner, version, lease_until) VALUES (?, NULL, 0, NULL)",
                    (session_id,),
                )
                # 判过期、换 owner、version 递增放在同一条 UPDATE 里；
                # 先查后写会让两个等待者同时认为自己拿到了锁。
                updated = conn.execute(
                    "UPDATE session_locks SET owner = ?, version = version + 1, "
                    "lease_until = " + _DB_NOW + " + ? "
                    "WHERE session_id = ? AND "
                    "(owner IS NULL OR lease_until < " + _DB_NOW + ")",
                    (owner, self._lease_seconds, session_id),
                )
                # rowcount == 1，抢锁成功
                if updated.rowcount == 1:
                    row = conn.execute(
                        "SELECT version FROM session_locks WHERE session_id = ?",
                        (session_id,),
                    ).fetchone()
                    return SessionLock(self._db_path, session_id, owner,
                                       int(row["version"]), self._lease_seconds)
            finally:
                conn.close()

            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"获取会话锁超时：{session_id}")
            time.sleep(POLL_SECONDS * (1.0 + random.random()))

    def _validate_lock_handle(self, session_id: str, lock: SessionLock) -> None:
        """开事务前校验锁凭证对象本身（类型、库路径、是否已释放、会话是否匹配），不查库。"""
        if not isinstance(lock, SessionLock):
            raise TypeError("lock 必须是 session_lock() 返回的锁凭证")
        if lock._db_path != self._db_path:
            raise LockLost("锁凭证来自另一个库")
        if lock._released:
            raise LockLost(f"锁已释放：{session_id}")
        if lock._session_id != session_id:
            raise ValueError("锁凭证与要提交的会话不一致")

    @staticmethod
    def _require_lock_held(conn: sqlite3.Connection, lock: SessionLock) -> None:
        """在同一事务内查锁行，要求 owner 和 version 仍与凭证一致；否则抛 LockLost。"""
        row = conn.execute(
            "SELECT owner, version FROM session_locks WHERE session_id = ?",
            (lock._session_id,),
        ).fetchone()
        if row is None or row["owner"] != lock._owner or row["version"] != lock._version:
            raise LockLost(f"锁已被抢走：{lock._session_id}")


class _LockContext:
    """session_lock() 返回的上下文管理器：进入时抢锁，退出时释放。"""

    def __init__(self, store: SessionStore, session_id: str,
                 timeout: float | None) -> None:
        self._store = store
        self._session_id = session_id
        self._timeout = timeout
        self._lock: SessionLock | None = None

    def __enter__(self) -> SessionLock:
        self._lock = self._store._acquire(self._session_id, self._timeout)
        return self._lock

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if self._lock is not None:
            self._lock._release()
        return False


def _connect(path: Path) -> sqlite3.Connection:
    """临时打开一个数据库连接（用完由调用方关闭），并统一设置 PRAGMA（SQLite 的设置语句）。

    只对本次连接有效的两项：
    - busy_timeout：别的连接正在写库时，本连接最多等多久才报 "database is locked"；
    - synchronous = NORMAL：写入落盘强度中等——进程崩溃不会坏库，断电时可能丢最后一条提交。

    这两项每开一个新连接都要重新设，所以收在这一处，免得漏配。
    """
    conn = sqlite3.connect(path, isolation_level=None, timeout=BUSY_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT_SECONDS * 1000)}")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _loads_list(raw: str) -> list[str]:
    """把 JSON 数组列还原成字符串列表。"""
    return list(json.loads(raw))


def _session_params(state: SessionState) -> tuple:
    return (
        state.session_id, state.student_id, state.lesson_id, state.mode,
        state.step, 1 if state.done else 0, state.correct_count,
        state.wrong_count, state.pending_question,
        json.dumps(list(state.asked), ensure_ascii=False),
    )


def _session_from_row(row: sqlite3.Row) -> SessionState:
    return SessionState(
        session_id=row["session_id"],
        student_id=row["student_id"],
        lesson_id=row["lesson_id"],
        mode=row["mode"],
        step=row["step"],
        done=bool(row["done"]),
        correct_count=row["correct_count"],
        wrong_count=row["wrong_count"],
        pending_question=row["pending_question"],
        asked=tuple(_loads_list(row["asked"])),
    )


def _message_from_row(row: sqlite3.Row) -> Message:
    return Message(role=row["role"], text=row["text"],
                   at=datetime.fromisoformat(row["at"]))
