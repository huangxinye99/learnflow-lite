"""会话存储：会话状态、历史、幂等记录与租约锁。接口由 WP0 冻结，实现归 WP2。

存储层是 Engine 唯一写库的地方：一个回合的状态、两条历史消息和幂等记录在同一个
事务里提交。模型调用绝不能放在数据库事务内，否则一个会话等模型时会锁住别的会话
（README「可靠性」最后一条）。

锁和库放在同一个类里是有意为之：锁行与提交共享同一事务边界，拆开会把「提交时仍
持有这把锁」变成调用方自觉。真正要收口的是方言与连接策略，不是类的个数。
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Sequence

from .models import Message, Reply, SessionState

LEASE_SECONDS: float = 120.0
"""租约时长。必须大于单次模型调用超时（QwenLLM 默认 60 秒），否则模型还没返回锁已过期。"""

POLL_SECONDS: float = 0.05
"""抢锁失败后的重试间隔。"""


class LockLost(RuntimeError):
    """锁已被其他进程抢走。

    refresh() 或 commit_turn() 的 fence 校验发现不符时抛；Engine 转成 TurnFailed，
    整轮不落库，同一个 client_msg_id 可以重试。
    """


class SessionLock:
    """会话租约锁的句柄。只持元数据（path/session_id/owner/fence），不持有连接。"""

    @property
    def fence(self) -> int:
        """锁的递增序号；提交时用它证明仍持有同一把锁。"""
        raise NotImplementedError

    def refresh(self) -> None:
        """把租约续到 now + lease_seconds；续约不改变 fence。

        Raises:
            LockLost: 租约已被其他进程抢走。
        """
        raise NotImplementedError


class SessionStore:
    """会话状态的持久化与租约锁。

    无连接 facade：每次操作短开连接，实例可被同进程的多个 Engine、多个线程共用。
    """

    def __init__(self, path: str | Path, *, lease_seconds: float = LEASE_SECONDS) -> None:
        """打开（必要时创建）db_path 指向的库。

        Args:
            path: SQLite 文件路径；父目录不存在时创建。不支持 ":memory:"。
            lease_seconds: 租约时长；测试可缩短。过期判定用数据库时间，不读注入 clock。
        """
        raise NotImplementedError

    def close(self) -> None:
        """设置关闭标记并释放内部资源；可重复调用。

        无连接 facade 下没有常驻连接，关闭通常是空操作，保留是为了生命周期成对。
        """
        raise NotImplementedError

    def create_session(self, state: SessionState) -> None:
        """写入一个新会话的初始状态。"""
        raise NotImplementedError

    def get_session(self, session_id: str) -> SessionState:
        """读取会话状态。

        Raises:
            KeyError: 会话不存在。
        """
        raise NotImplementedError

    def commit_turn(self, state: SessionState, messages: Sequence[Message],
                    client_msg_id: str | None, reply: Reply, *,
                    lock: SessionLock) -> None:
        """原子提交一个成功回合，并在同一事务内校验仍持有 lock。

        Args:
            state: 回合结束后的会话状态。
            messages: 本回合追加的历史消息，按顺序（学生、回复）。
            client_msg_id: 幂等 ID；None 表示这句没带 ID，不写幂等记录。
            reply: 首次处理的回复，重发同一 ID 时原样返回。
            lock: session_lock() 取得的句柄；fence 不符说明锁已被抢走。

        Raises:
            LockLost: fence 已过期，整轮不落库。
        """
        raise NotImplementedError

    def get_messages(self, session_id: str, limit: int | None = None) -> list[Message]:
        """按时间顺序返回历史消息；limit 给定时只返回最新 limit 条。"""
        raise NotImplementedError

    def get_reply(self, session_id: str, client_msg_id: str) -> Reply | None:
        """查这个会话里该幂等 ID 首次处理的回复；没有则返回 None。"""
        raise NotImplementedError

    def session_lock(self, session_id: str, *,
                     timeout: float | None = None) -> AbstractContextManager[SessionLock]:
        """获取会话级租约锁，获取不到就等待。

        Args:
            session_id: 会话 ID，锁的粒度。
            timeout: 最长等待秒数；None 表示一直等（README「可靠性」要求后者）。

        Returns:
            带 fence 的句柄；离开 with 时按 owner+fence 释放。
        """
        raise NotImplementedError
