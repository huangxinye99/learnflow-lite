"""共享测试夹具。WP0 定稿，其他会话只许追加，不得改名或删除（见 docs/decisions.md）。

ROOT 插到 sys.path 最前面：工作树里的代码必须优先于主检出的 editable 安装，
否则测试跑的是主检出，见 AGENTS.md §0.2。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from learnflow.clock import Clock  # noqa: E402
from learnflow.engine import Engine  # noqa: E402
from learnflow.llm import ScriptedLLM  # noqa: E402
from learnflow.models import Course, Lesson, SessionState  # noqa: E402
from learnflow.modes import Mode, load_mode  # noqa: E402

SAMPLES = ROOT / "samples"
DEFAULT_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class FixedClock:
    """按顺序返回给定时间；用完后停在最后一个。"""

    def __init__(self, *times: datetime) -> None:
        if not times:
            times = (DEFAULT_NOW,)
        for moment in times:
            if moment.tzinfo is None:
                raise ValueError("FixedClock 只接受带时区的时间")
        self._times = list(times)

    def now(self) -> datetime:
        if len(self._times) > 1:
            return self._times.pop(0)
        return self._times[0]


class StepClock:
    """每次 now() 前进固定步长，用来断言时间顺序。"""

    def __init__(self, start: datetime = DEFAULT_NOW,
                 delta: timedelta = timedelta(seconds=1)) -> None:
        if start.tzinfo is None:
            raise ValueError("StepClock 只接受带时区的时间")
        self._current = start
        self._delta = delta

    def now(self) -> datetime:
        current = self._current
        self._current += self._delta
        return current


@pytest.fixture
def repo_root() -> Path:
    return ROOT


@pytest.fixture
def samples_dir() -> Path:
    return SAMPLES


@pytest.fixture
def clock() -> Clock:
    return FixedClock(DEFAULT_NOW)


@pytest.fixture
def fixed_clock() -> FixedClock:
    return FixedClock(DEFAULT_NOW)


@pytest.fixture
def step_clock() -> StepClock:
    return StepClock()


@pytest.fixture
def clock_factory() -> Callable[..., FixedClock]:
    return FixedClock


@pytest.fixture
def course_dict() -> dict[str, Any]:
    path = SAMPLES / "cell_biology.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def course(course_dict: dict[str, Any]) -> Course:
    return Course.from_dict(course_dict)


@pytest.fixture
def lesson(course: Course) -> Lesson:
    return course.lesson("cells")


@pytest.fixture
def course_mode() -> Mode:
    return load_mode(SAMPLES / "modes" / "course.json")


@pytest.fixture
def pretest_mode() -> Mode:
    return load_mode(SAMPLES / "modes" / "pretest.json")


@pytest.fixture
def modes(course_mode: Mode, pretest_mode: Mode) -> dict[str, Mode]:
    return {"course": course_mode, "pretest": pretest_mode}


@pytest.fixture
def mode_dict_factory() -> Callable[..., dict[str, Any]]:
    def make(**overrides: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": "course",
            "start": "explain",
            "steps": {
                "explain": {
                    "tools": ["explain"],
                    "next": [{"when": {"after_tool": "explain"}, "to": "practice"}],
                },
                "practice": {
                    "tools": ["ask_question", "grade_answer"],
                    "next": [{"when": {"correct_count": 2}, "to": "done"}],
                },
                "done": {"tools": [], "next": []},
            },
        }
        data.update(overrides)
        return data

    return make


@pytest.fixture
def write_mode_file(tmp_path: Path) -> Callable[..., Path]:
    def write(data: dict[str, Any] | str, name: str = "mode.json") -> Path:
        path = tmp_path / name
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        path.write_text(text, encoding="utf-8")
        return path

    return write


@pytest.fixture
def session_state_factory() -> Callable[..., SessionState]:
    def make(**overrides: Any) -> SessionState:
        fields: dict[str, Any] = {
            "session_id": "sess-1",
            "student_id": "s1",
            "lesson_id": "cells",
            "mode": "course",
            "step": "explain",
            "done": False,
            "correct_count": 0,
            "wrong_count": 0,
            "pending_question": None,
            "asked": (),
        }
        fields.update(overrides)
        return SessionState(**fields)

    return make


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "db.sqlite"


@pytest.fixture
def make_llm() -> Callable[..., ScriptedLLM]:
    def make(*responses: Any) -> ScriptedLLM:
        return ScriptedLLM(list(responses))

    return make


@pytest.fixture
def make_engine(course: Course, modes: dict[str, Mode],
                db_path: Path) -> Callable[..., Engine]:
    def make(llm: Any = None, clock: Clock | None = None,
             path: Path | None = None, max_tool_rounds: int = 4) -> Engine:
        return Engine(
            path or db_path,
            course,
            modes,
            llm if llm is not None else ScriptedLLM([]),
            clock if clock is not None else FixedClock(DEFAULT_NOW),
            max_tool_rounds,
        )

    return make


@pytest.fixture
def engine(make_engine: Callable[..., Engine]) -> Engine:
    return make_engine()
