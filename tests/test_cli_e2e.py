"""命令行端到端：不替换 Engine / load_mode，用真实课程、学习方式、SQLite 与 DemoLLM 跑四个子命令。

tests/test_cli.py 用 FakeEngine 隔离参数解析、输出文案与错误映射；这里只钉「命令行 → 真实
Engine → DemoLLM → SQLite」的接线，对应开发计划里「WP6 接真 Engine 端到端」那一步。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from learnflow import cli

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"


def _base_args(db_path: Path) -> list[str]:
    """固定走 samples 里的真实课程与方式；只把库放进 tmp_path，避免污染根目录。"""
    return [
        "--db", str(db_path),
        "--course", str(SAMPLES / "cell_biology.json"),
        "--modes", str(SAMPLES / "modes"),
        "--llm", "demo",
    ]


def _run_cli(
    capsys: pytest.CaptureFixture[str], db_path: Path, *command: str
) -> tuple[int, str, str]:
    code = cli.main([*_base_args(db_path), *command])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _state_fields(output: str) -> dict[str, str]:
    return dict(line.split(": ", 1) for line in output.strip().splitlines())


def test_cli_real_engine_full_flow(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """start → say → say → state → history 全走真引擎与 DemoLLM。"""
    db_path = tmp_path / "learnflow.db"

    code, out, err = _run_cli(capsys, db_path, "start", "s1", "cells", "course")
    assert (code, err) == (0, "")
    session_id = out.strip()
    assert session_id and "\n" not in session_id

    # 第一步只有 explain：DemoLLM 调 explain，推进到 practice 后再调 ask_question
    code, out, err = _run_cli(capsys, db_path, "say", session_id, "开始")
    assert (code, err) == (0, "")
    assert "细胞是生命的基本单位" in out
    assert "下列哪种细胞没有细胞核？" in out
    assert "A. 植物细胞" in out
    assert out.rstrip().endswith("[step: practice]")

    # 学生答 B：DemoLLM 调 grade_answer 判对，再调 ask_question 出下一题
    code, out, err = _run_cli(capsys, db_path, "say", session_id, "B")
    assert (code, err) == (0, "")
    assert '{"result": "correct"}' in out
    assert "细胞膜的基本结构是？" in out
    assert out.rstrip().endswith("[step: practice]")

    code, out, err = _run_cli(capsys, db_path, "state", session_id)
    assert (code, err) == (0, "")
    fields = _state_fields(out)
    assert fields["session_id"] == session_id
    assert fields["student_id"] == "s1"
    assert fields["lesson_id"] == "cells"
    assert fields["mode"] == "course"
    assert fields["step"] == "practice"
    assert fields["done"] == "false"
    assert fields["correct_count"] == "1"
    assert fields["wrong_count"] == "0"
    assert fields["pending_question"] == "cells-q2"
    assert fields["asked"] == "cells-q1,cells-q2"

    code, out, err = _run_cli(capsys, db_path, "history", session_id)
    assert (code, err) == (0, "")
    headers = re.findall(r"^\[[^\]]+\] (student|assistant):", out, flags=re.MULTILINE)
    assert headers == ["student", "assistant", "student", "assistant"]
    assert "student: 开始" in out
    assert "student: B" in out


def test_cli_real_engine_unknown_session_exits_1_without_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """真引擎的 KeyError 要被 CLI 翻成一句 stderr 提示，退出码 1，且不带 traceback。"""
    code, out, err = _run_cli(capsys, tmp_path / "learnflow.db", "say", "ghost", "你好")
    assert code == 1
    assert out == ""
    assert "会话不存在" in err
    assert "Traceback" not in err


def test_cli_real_engine_unknown_lesson_or_mode_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "learnflow.db"
    for command in (
        ("start", "s1", "ghost-lesson", "course"),
        ("start", "s1", "cells", "ghost-mode"),
    ):
        code, out, err = _run_cli(capsys, db_path, *command)
        assert code == 1
        assert out == ""
        assert "课程或学习方式不存在" in err
        assert "Traceback" not in err
