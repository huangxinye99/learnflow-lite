"""命令行测试：锁住 CLI 的输出格式、错误文案与退出码

`Engine` 与 `load_mode` 都换成替身，所以本文件只覆盖参数解析、装载顺序、输出格式、错误
映射与 close 收尾；真引擎跑进来的端到端行为不在本文件范围内。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from learnflow import cli
from learnflow.clock import SystemClock
from learnflow.engine import TurnFailed
from learnflow.llm import DemoLLM, LLMError
from learnflow.models import Course, Message, Reply, SessionState
from learnflow.modes import Mode, ModeConfigError, Step


class ModeStub:
    """load_mode 的替身：默认按文件名词干生成 Mode，可注入异常和重名。"""

    def __init__(self) -> None:
        self.raised: dict[str, Exception] = {}
        self.names: dict[str, str] = {}

    def __call__(self, source: Any) -> Mode:
        path = Path(source)
        if path.name in self.raised:
            raise self.raised[path.name]
        name = self.names.get(path.name, path.stem)
        return Mode(name=name, start="a", steps={"a": Step("a", (), ())})


@pytest.fixture
def fake_engine(monkeypatch: pytest.MonkeyPatch) -> type:
    """把 cli.Engine 换成只记录调用的替身。

    行为的注入点是类属性（`reply` / `state_value` / `history_value` / `errors`）：每个用例
    拿到一个全新的类，不会互相串味。替身必须实现冻结的 5 个公共方法。
    """

    class FakeEngine:
        instances: list[Any] = []
        reply = Reply(text="", step="explain", done=False)
        state_value: SessionState | None = None
        history_value: list[Message] = []
        errors: dict[str, Exception] = {}
        init_error: Exception | None = None

        def __init__(self, db_path, course, modes, llm, clock, max_tool_rounds=4) -> None:
            if FakeEngine.init_error is not None:
                raise FakeEngine.init_error
            self.db_path = db_path
            self.course = course
            self.modes = modes
            self.llm = llm
            self.clock = clock
            self.max_tool_rounds = max_tool_rounds
            self.calls: list[tuple[Any, ...]] = []
            self.closed = False
            FakeEngine.instances.append(self)

        def start_session(self, student_id, lesson_id, mode_name):
            self.calls.append(("start_session", student_id, lesson_id, mode_name))
            self._raise("start_session")
            return "sess-1"

        def state(self, session_id):
            self.calls.append(("state", session_id))
            self._raise("state")
            return FakeEngine.state_value

        def history(self, session_id):
            self.calls.append(("history", session_id))
            self._raise("history")
            return FakeEngine.history_value

        def handle_message(self, session_id, text, client_msg_id=None):
            self.calls.append(("handle_message", session_id, text, client_msg_id))
            self._raise("handle_message")
            return FakeEngine.reply

        def close(self):
            self.closed = True

        def _raise(self, name: str) -> None:
            if name in FakeEngine.errors:
                raise FakeEngine.errors[name]

    monkeypatch.setattr(cli, "Engine", FakeEngine)
    return FakeEngine


@pytest.fixture
def mode_stub(monkeypatch: pytest.MonkeyPatch) -> ModeStub:
    stub = ModeStub()
    monkeypatch.setattr(cli, "load_mode", stub)
    return stub


@pytest.fixture
def modes_dir(tmp_path: Path) -> Path:
    root = tmp_path / "modes"
    root.mkdir()
    (root / "course.json").write_text('{"name": "course"}', encoding="utf-8")
    (root / "pretest.json").write_text('{"name": "pretest"}', encoding="utf-8")
    return root


@pytest.fixture
def course_file(repo_root: Path) -> Path:
    return repo_root / "samples" / "cell_biology.json"


@pytest.fixture
def argv(fake_engine: type, mode_stub: ModeStub, modes_dir: Path,
         tmp_path: Path, course_file: Path) -> list[str]:
    """默认参数的完整前缀；用例 append 子命令即可。"""
    return ["--db", str(tmp_path / "db.sqlite"),
            "--course", str(course_file), "--modes", str(modes_dir)]


def run(argv: list[str], capsys) -> tuple[int, str, str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_exit(argv: list[str], capsys) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as info:
        cli.main(argv)
    captured = capsys.readouterr()
    return int(info.value.code), captured.out, captured.err


# ------------------------------------------------------------------ start


def test_start_prints_session_id_alone(argv, capsys) -> None:
    code, out, err = run([*argv, "start", "s1", "cells", "course"], capsys)

    assert code == 0
    assert out == "sess-1\n"
    assert err == ""


def test_start_passes_student_lesson_and_mode(fake_engine, argv, capsys) -> None:
    run([*argv, "start", "s1", "cells", "pretest"], capsys)

    assert fake_engine.instances[0].calls == [("start_session", "s1", "cells", "pretest")]


def test_start_wires_engine_arguments(fake_engine, argv, tmp_path, capsys) -> None:
    run([*argv, "start", "s1", "cells", "course"], capsys)

    engine = fake_engine.instances[0]
    assert engine.db_path == str(tmp_path / "db.sqlite")
    assert isinstance(engine.course, Course)
    assert engine.course.lesson("cells").id == "cells"
    assert set(engine.modes) == {"course", "pretest"}
    assert all(isinstance(mode, Mode) for mode in engine.modes.values())
    assert isinstance(engine.llm, DemoLLM)
    assert isinstance(engine.clock, SystemClock)
    assert engine.max_tool_rounds == 4


def test_start_unknown_lesson_or_mode_exits_1(fake_engine, argv, capsys) -> None:
    fake_engine.errors["start_session"] = KeyError("nope")

    code, out, err = run([*argv, "start", "s1", "nope", "course"], capsys)

    assert code == 1
    assert out == ""
    assert "课程或学习方式不存在" in err
    assert "nope" in err
    assert "Traceback" not in err


# ------------------------------------------------------------------ say


def test_say_prints_reply_then_step(fake_engine, argv, capsys) -> None:
    fake_engine.reply = Reply(text="讲完了，我们来做题。", step="practice", done=False)

    code, out, err = run([*argv, "say", "sess-1", "开始"], capsys)

    assert code == 0
    assert out == "讲完了，我们来做题。\n\n[step: practice]\n"
    assert err == ""


def test_say_marks_finished_turn(fake_engine, argv, capsys) -> None:
    fake_engine.reply = Reply(text="下课。", step="done", done=True)

    _, out, _ = run([*argv, "say", "sess-1", "结束"], capsys)

    assert out == "下课。\n\n[step: done] [done]\n"


def test_say_with_empty_reply_text_only_prints_step(fake_engine, argv, capsys) -> None:
    fake_engine.reply = Reply(text="", step="practice", done=False)

    _, out, _ = run([*argv, "say", "sess-1", ""], capsys)

    assert out == "[step: practice]\n"


def test_say_passes_text_and_no_client_msg_id(fake_engine, argv, capsys) -> None:
    run([*argv, "say", "sess-1", "开始"], capsys)

    assert fake_engine.instances[0].calls == [("handle_message", "sess-1", "开始", None)]


def test_say_turn_failed_exits_1(fake_engine, argv, capsys) -> None:
    fake_engine.errors["handle_message"] = TurnFailed("模型连不上")

    code, out, err = run([*argv, "say", "sess-1", "开始"], capsys)

    assert code == 1
    assert out == ""
    assert "模型调用失败，这句话没有保存" in err
    assert "模型连不上" in err
    assert "Traceback" not in err


def test_say_llm_error_exits_1(fake_engine, argv, capsys) -> None:
    fake_engine.errors["handle_message"] = LLMError("限流")

    code, _, err = run([*argv, "say", "sess-1", "开始"], capsys)

    assert code == 1
    assert "模型调用失败，这句话没有保存" in err
    assert "Traceback" not in err


def test_say_unknown_session_exits_1(fake_engine, argv, capsys) -> None:
    fake_engine.errors["handle_message"] = KeyError("ghost")

    code, out, err = run([*argv, "say", "ghost", "开始"], capsys)

    assert code == 1
    assert out == ""
    assert "会话不存在" in err
    assert "Traceback" not in err


# ------------------------------------------------------------------ state


def test_state_prints_every_field(fake_engine, argv, capsys) -> None:
    fake_engine.state_value = SessionState(
        session_id="sess-1", student_id="s1", lesson_id="cells", mode="course",
        step="practice", done=False, correct_count=2, wrong_count=1,
        pending_question="cells-q3", asked=("cells-q1", "cells-q2", "cells-q3"),
    )

    code, out, err = run([*argv, "state", "sess-1"], capsys)

    assert code == 0
    assert out == (
        "session_id: sess-1\n"
        "student_id: s1\n"
        "lesson_id: cells\n"
        "mode: course\n"
        "step: practice\n"
        "done: false\n"
        "correct_count: 2\n"
        "wrong_count: 1\n"
        "pending_question: cells-q3\n"
        "asked: cells-q1,cells-q2,cells-q3\n"
    )
    assert err == ""


def test_state_shows_dashes_for_empty_fields(fake_engine, argv, capsys) -> None:
    fake_engine.state_value = SessionState(
        session_id="sess-1", student_id="s1", lesson_id="cells", mode="course",
        step="done", done=True, correct_count=0, wrong_count=0,
        pending_question=None, asked=(),
    )

    _, out, _ = run([*argv, "state", "sess-1"], capsys)

    assert "done: true\n" in out
    assert "pending_question: -\n" in out
    assert out.endswith("asked: -\n")


def test_state_unknown_session_exits_1(fake_engine, argv, capsys) -> None:
    fake_engine.errors["state"] = KeyError("ghost")

    code, out, err = run([*argv, "state", "ghost"], capsys)

    assert code == 1
    assert out == ""
    assert "会话不存在" in err
    assert "Traceback" not in err


# ---------------------------------------------------------------- history


def test_history_prints_one_line_per_message(fake_engine, argv, capsys) -> None:
    start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    later = datetime(2026, 1, 1, 0, 0, 5, tzinfo=timezone.utc)
    fake_engine.history_value = [
        Message("student", "开始", start),
        Message("assistant", "我们来看细胞。", later),
    ]

    code, out, err = run([*argv, "history", "sess-1"], capsys)

    assert code == 0
    assert out == (
        "[2026-01-01T00:00:00+00:00] student: 开始\n"
        "[2026-01-01T00:00:05+00:00] assistant: 我们来看细胞。\n"
    )
    assert err == ""


def test_history_empty_prints_nothing(fake_engine, argv, capsys) -> None:
    fake_engine.history_value = []

    code, out, err = run([*argv, "history", "sess-1"], capsys)

    assert code == 0
    assert out == ""
    assert err == ""


def test_history_unknown_session_exits_1(fake_engine, argv, capsys) -> None:
    fake_engine.errors["history"] = KeyError("ghost")

    code, _, err = run([*argv, "history", "ghost"], capsys)

    assert code == 1
    assert "会话不存在" in err
    assert "Traceback" not in err


# ------------------------------------------------------- 装载与错误映射


def test_missing_course_file_exits_1(
    fake_engine, mode_stub, modes_dir, tmp_path, capsys
) -> None:
    code, out, err = run(
        ["--db", str(tmp_path / "db.sqlite"), "--course", str(tmp_path / "nope.json"),
         "--modes", str(modes_dir), "start", "s1", "cells", "course"],
        capsys,
    )

    assert code == 1
    assert out == ""
    assert "课程文件不存在" in err
    assert fake_engine.instances == []


def test_invalid_course_json_exits_1(
    fake_engine, mode_stub, modes_dir, tmp_path, capsys
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")

    code, _, err = run(
        ["--db", str(tmp_path / "db.sqlite"), "--course", str(bad),
         "--modes", str(modes_dir), "start", "s1", "cells", "course"],
        capsys,
    )

    assert code == 1
    assert "不是合法 JSON" in err
    assert "Traceback" not in err


def test_missing_modes_dir_exits_1(
    fake_engine, mode_stub, tmp_path, course_file, capsys
) -> None:
    code, _, err = run(
        ["--db", str(tmp_path / "db.sqlite"), "--course", str(course_file),
         "--modes", str(tmp_path / "nope"), "start", "s1", "cells", "course"],
        capsys,
    )

    assert code == 1
    assert "学习方式目录不存在或不是目录" in err
    assert fake_engine.instances == []


def test_modes_dir_without_json_exits_1(
    fake_engine, mode_stub, tmp_path, course_file, capsys
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    code, _, err = run(
        ["--db", str(tmp_path / "db.sqlite"), "--course", str(course_file),
         "--modes", str(empty), "start", "s1", "cells", "course"],
        capsys,
    )

    assert code == 1
    assert "没有 *.json" in err


def test_bad_mode_config_names_the_file(
    fake_engine, mode_stub, modes_dir, argv, capsys
) -> None:
    mode_stub.raised["course.json"] = ModeConfigError("tools 里有重复的工具")

    code, _, err = run([*argv, "start", "s1", "cells", "course"], capsys)

    assert code == 1
    assert "学习方式配置不合法" in err
    assert "course.json" in err
    assert "tools 里有重复的工具" in err


def test_duplicate_mode_name_exits_1(fake_engine, mode_stub, modes_dir, argv, capsys) -> None:
    mode_stub.names["pretest.json"] = "course"

    code, _, err = run([*argv, "start", "s1", "cells", "course"], capsys)

    assert code == 1
    assert "学习方式名重复：course" in err
    assert "course.json" in err and "pretest.json" in err


def test_qwen_without_key_exits_1(
    fake_engine, mode_stub, modes_dir, tmp_path, course_file,
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)

    code, out, err = run(
        ["--llm", "qwen", "--db", str(tmp_path / "db.sqlite"), "--course", str(course_file),
         "--modes", str(modes_dir), "start", "s1", "cells", "course"],
        capsys,
    )

    assert code == 1
    assert out == ""
    assert "DASHSCOPE_API_KEY" in err
    # 缺 key 要在建库、读课程之前发现：替身一次都不该被构造
    assert fake_engine.instances == []
    assert "Traceback" not in err


def test_defaults_follow_readme(fake_engine, mode_stub, monkeypatch, repo_root, capsys) -> None:
    monkeypatch.chdir(repo_root)

    code, _, err = run(["start", "s1", "cells", "course"], capsys)

    assert code == 0
    engine = fake_engine.instances[0]
    assert engine.db_path == "learnflow.db"
    assert isinstance(engine.course, Course)
    assert engine.course.lesson("cells").id == "cells"
    assert set(engine.modes) == {"course", "pretest"}
    assert err == ""


# ------------------------------------------------------------------ 兜底


def test_unexpected_error_is_reported_in_one_line(fake_engine, argv, capsys) -> None:
    fake_engine.errors["state"] = RuntimeError("会话存储坏了")

    code, out, err = run([*argv, "state", "sess-1"], capsys)

    assert code == 1
    assert out == ""
    assert err == "内部错误：RuntimeError: 会话存储坏了\n"
    assert "Traceback" not in err


def test_exception_without_message_leaves_no_dangling_colon(fake_engine, argv, capsys) -> None:
    fake_engine.errors["state"] = NotImplementedError()

    code, _, err = run([*argv, "state", "sess-1"], capsys)

    assert code == 1
    assert err == "内部错误：NotImplementedError\n"


def test_unopenable_db_exits_1(fake_engine, argv, capsys) -> None:
    fake_engine.init_error = OSError("磁盘只读")

    code, out, err = run([*argv, "state", "sess-1"], capsys)

    assert code == 1
    assert out == ""
    assert err == "数据库操作失败：磁盘只读\n"


# ------------------------------------------------------------- 参数与收尾


@pytest.mark.parametrize("argv_tail", [
    [],                                   # 没有子命令
    ["bogus"],                            # 未知子命令
    ["start", "s1", "cells"],             # 缺 MODE
    ["say", "sess-1"],                    # 缺 TEXT
    ["--llm", "gpt", "state", "x"],       # 未知模型
])
def test_usage_errors_exit_2(argv_tail, capsys) -> None:
    code, out, err = run_exit(argv_tail, capsys)

    assert code == 2
    assert out == ""
    assert "usage" in err.lower()


def test_help_exits_0(capsys) -> None:
    code, out, _ = run_exit(["--help"], capsys)

    assert code == 0
    assert "usage" in out.lower()
    assert "start" in out and "say" in out and "state" in out and "history" in out


def test_engine_is_closed_after_success(fake_engine, argv, capsys) -> None:
    run([*argv, "state", "sess-1"], capsys)

    assert fake_engine.instances[0].closed is True


def test_engine_is_closed_after_failure(fake_engine, argv, capsys) -> None:
    fake_engine.errors["state"] = KeyError("ghost")

    run([*argv, "state", "ghost"], capsys)

    assert fake_engine.instances[0].closed is True
