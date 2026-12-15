"""双进程用例的子进程入口：
python tests/_proc_helper.py DB SESSION_ID TEXT CMID DELAY MODE_FILE MARKER_FILE ROLE

ROLE 为 lead 时，进入模型调用就写 MARKER_FILE 再睡 DELAY 秒，保证这段时间轮到自己持锁；
ROLE 为 follow 时先等 MARKER_FILE 出现再发消息，确保两个进程真的在争同一把会话锁。

退出码：0 处理成功；1 处理失败（traceback 走 stderr，父进程据此诊断）；2 参数不对。
子进程不读 conftest，必须自己把工作树根放进 sys.path；否则会导入主检出的 editable
安装，测的就是另一份代码（AGENTS.md §0.2）。
"""
from __future__ import annotations

import sys
import time
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from learnflow.clock import SystemClock  # noqa: E402
from learnflow.engine import Engine  # noqa: E402
from learnflow.llm import ScriptedLLM  # noqa: E402
from learnflow.models import Course, LLMResponse  # noqa: E402
from learnflow.modes import load_mode  # noqa: E402

MARKER_POLL_SECONDS = 0.02


class SlowLLM:
    """进入模型调用时写标记文件再睡 delay 秒，让持锁窗口覆盖另一个进程的取锁尝试。"""

    def __init__(self, reply: str, delay: float, marker: Path | None = None) -> None:
        self._inner = ScriptedLLM([LLMResponse(text=reply)])
        self._delay = delay
        self._marker = marker

    def complete(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]]) -> LLMResponse:
        if self._marker is not None:
            self._marker.write_text("entered", encoding="utf-8")
        time.sleep(self._delay)
        return self._inner.complete(messages, tools)


def _wait_for_marker(marker: Path, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not marker.exists():
        if time.monotonic() > deadline:
            raise TimeoutError(f"等待 {marker} 超时：lead 进程没有进入模型调用")
        time.sleep(MARKER_POLL_SECONDS)


def main(argv: list[str]) -> int:
    if len(argv) != 8:
        print(
            "usage: _proc_helper.py DB SESSION_ID TEXT CMID DELAY MODE_FILE MARKER_FILE ROLE",
            file=sys.stderr,
        )
        return 2
    db_path, session_id, text, client_msg_id, delay, mode_file, marker_arg, role = argv
    if role not in {"lead", "follow"}:
        print(f"role 只能是 lead 或 follow，收到 {role!r}", file=sys.stderr)
        return 2
    marker = Path(marker_arg)
    try:
        course = Course.load(ROOT / "samples" / "cell_biology.json")
        mode = load_mode(mode_file)
        engine = Engine(db_path, course, {mode.name: mode},
                        SlowLLM(f"回复-{text}", float(delay), marker if role == "lead" else None),
                        SystemClock())
        try:
            if role == "follow":
                _wait_for_marker(marker)
            engine.handle_message(session_id, text, client_msg_id)
        finally:
            engine.close()
    except Exception:  # 子进程的失败必须留在 stderr 里，父进程才能诊断
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
