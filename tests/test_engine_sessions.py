"""Engine 会话入口与课程数据校验。"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import replace

import pytest

from learnflow.engine import Engine
from learnflow.llm import ScriptedLLM
from learnflow.models import Course, SessionState
from learnflow.modes import load_mode


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "2", None])
def test_invalid_max_tool_rounds_raises_before_creating_db(
    make_engine, db_path, bad
) -> None:
    with pytest.raises(ValueError):
        make_engine(max_tool_rounds=bad)
    assert not db_path.exists()


def test_start_session_persists_initial_state_and_history(make_engine) -> None:
    engine = make_engine()
    sid = engine.start_session("s1", "cells", "course")

    assert re.fullmatch(r"[0-9a-f]{32}", sid)
    assert engine.state(sid) == SessionState(
        session_id=sid,
        student_id="s1",
        lesson_id="cells",
        mode="course",
        step="explain",
        done=False,
        correct_count=0,
        wrong_count=0,
        pending_question=None,
        asked=(),
    )
    assert engine.history(sid) == []
    engine.close()
    engine.close()


def test_terminal_start_step_is_done_immediately(
    db_path, course, fixed_clock
) -> None:
    mode = load_mode(
        {
            "name": "terminal",
            "start": "done",
            "steps": {"done": {"tools": [], "next": []}},
        }
    )
    engine = Engine(
        db_path, course, {"terminal": mode}, ScriptedLLM([]), fixed_clock
    )
    sid = engine.start_session("s1", "cells", "terminal")
    assert engine.state(sid).step == "done"
    assert engine.state(sid).done is True


def test_unknown_lesson_is_checked_before_unknown_mode(make_engine) -> None:
    engine = make_engine()
    with pytest.raises(KeyError) as exc:
        engine.start_session("s1", "no-lesson", "no-mode")
    assert exc.value.args == ("no-lesson",)
    with pytest.raises(KeyError) as exc:
        engine.start_session("s1", "cells", "no-mode")
    assert exc.value.args == ("no-mode",)


def test_unknown_session_raises_key_error(make_engine) -> None:
    engine = make_engine()
    with pytest.raises(KeyError) as exc:
        engine.state("ghost")
    assert exc.value.args == ("ghost",)
    with pytest.raises(KeyError) as exc:
        engine.history("ghost")
    assert exc.value.args == ("ghost",)


def _bad_course(course: Course, kind: str) -> Course:
    lesson = course.lesson("cells")
    question = lesson.questions[0]
    if kind == "duplicate-lessons":
        return replace(course, lessons=(lesson, lesson))
    if kind == "duplicate-questions":
        return replace(
            course, lessons=(replace(lesson, questions=(question, question)),)
        )
    if kind == "bad-answer":
        return replace(
            course,
            lessons=(replace(lesson, questions=(replace(question, answer="E"),)),),
        )
    if kind == "three-options":
        return replace(
            course,
            lessons=(
                replace(
                    lesson,
                    questions=(replace(question, options=question.options[:3]),),
                ),
            ),
        )
    if kind == "five-options":
        return replace(
            course,
            lessons=(
                replace(
                    lesson,
                    questions=(
                        replace(question, options=(*question.options, "E. more")),
                    ),
                ),
            ),
        )
    if kind == "empty-option":
        return replace(
            course,
            lessons=(
                replace(
                    lesson,
                    questions=(
                        replace(
                            question,
                            options=("", *question.options[1:]),
                        ),
                    ),
                ),
            ),
        )
    if kind == "blank-option":
        return replace(
            course,
            lessons=(
                replace(
                    lesson,
                    questions=(
                        replace(
                            question,
                            options=(" ", *question.options[1:]),
                        ),
                    ),
                ),
            ),
        )
    if kind == "non-string-option":
        return replace(
            course,
            lessons=(
                replace(
                    lesson,
                    questions=(
                        replace(
                            question,
                            options=(1, *question.options[1:]),  # type: ignore[arg-type]
                        ),
                    ),
                ),
            ),
        )
    raise AssertionError(f"unknown kind: {kind}")


@pytest.mark.parametrize(
    "kind",
    [
        "duplicate-lessons",
        "duplicate-questions",
        "bad-answer",
        "three-options",
        "five-options",
        "empty-option",
        "blank-option",
        "non-string-option",
    ],
)
def test_invalid_course_is_rejected_without_creating_session(
    db_path, modes, fixed_clock, course, kind
) -> None:
    engine = Engine(
        db_path,
        _bad_course(course, kind),
        modes,
        ScriptedLLM([]),
        fixed_clock,
    )
    with pytest.raises(ValueError):
        engine.start_session("s1", "cells", "course")
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM session").fetchone()[0] == 0


def test_whole_course_is_validated_even_for_good_lesson(
    db_path, modes, fixed_clock, course
) -> None:
    bad = _bad_course(course, "bad-answer").lessons[0]
    bad = replace(bad, id="broken")
    good = replace(course.lesson("cells"), id="cells")
    broker = replace(course, lessons=(good, bad))
    engine = Engine(db_path, broker, modes, ScriptedLLM([]), fixed_clock)
    with pytest.raises(ValueError):
        engine.start_session("s1", "cells", "course")


def test_normalized_answers_and_empty_question_banks_are_valid(
    db_path, modes, fixed_clock, course
) -> None:
    lesson = course.lesson("cells")
    question = lesson.questions[0]
    normalized = replace(lesson, id="normalized", questions=(
        replace(question, answer=f" {question.answer.lower()} "),
    ))
    empty = replace(lesson, id="empty", questions=())
    engine = Engine(
        db_path,
        replace(course, lessons=(normalized, empty)),
        modes,
        ScriptedLLM([]),
        fixed_clock,
    )
    assert engine.start_session("s1", "normalized", "course")
    assert engine.start_session("s1", "empty", "course")
