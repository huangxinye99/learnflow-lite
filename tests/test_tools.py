"""WP3：三个工具的行为用例（纯内存，不碰模型、网络与真实时钟）。

口径来源：README「三个工具」与 `docs/decisions.md` §3.2；出题轮转与「该课没题目」
两条补充口径写在 `learnflow/tools.py` 的模块 docstring 里。
"""
from __future__ import annotations

import json
from typing import Any

import pytest

from learnflow.models import Lesson, Question
from learnflow.tools import ToolResult, ask_question, execute, explain, grade_answer


def _payload(result: ToolResult) -> dict[str, Any]:
    """工具回执都是 JSON 文本；解析失败本身就是要暴露的 bug。"""
    data = json.loads(result.content)
    assert isinstance(data, dict)
    return data


def _ids(lesson: Lesson) -> tuple[str, ...]:
    return tuple(q.id for q in lesson.questions)


# ---------------------------------------------------------------- explain


def test_explain_returns_lesson_content_verbatim(lesson: Lesson,
                                                 session_state_factory) -> None:
    state = session_state_factory(step="explain")
    result = explain(state, lesson)

    assert result.content == lesson.content
    assert result.state is state


def test_explain_handles_empty_content(session_state_factory) -> None:
    lesson = Lesson(id="blank", title="空课", content="", questions=())
    state = session_state_factory()

    assert explain(state, lesson).content == ""


# ------------------------------------------------------------ ask_question


def test_ask_question_starts_with_first_question(lesson: Lesson,
                                                 session_state_factory) -> None:
    state = session_state_factory()
    result = ask_question(state, lesson)

    assert result.state.pending_question == "cells-q1"
    assert result.state.asked == ("cells-q1",)
    assert isinstance(result.state.asked, tuple)
    assert state.pending_question is None          # 输入状态不被就地修改
    assert state.asked == ()


def test_ask_question_payload_has_stem_and_options_but_no_answer(
        lesson: Lesson, session_state_factory) -> None:
    data = _payload(ask_question(session_state_factory(), lesson))
    question = lesson.questions[0]

    assert set(data) == {"id", "prompt", "options"}
    assert data["id"] == question.id
    assert data["prompt"] == question.prompt
    labeled = [f"{letter}. {text}" for letter, text in zip("ABCD", question.options)]
    assert data["options"] == labeled
    assert data["options"][0].startswith("A. ")
    assert isinstance(data["options"], list)
    assert "answer" not in data


def test_labeled_options_still_grade_by_letter(lesson: Lesson,
                                               session_state_factory) -> None:
    """选项带前缀只影响展示，判分仍按字母与题目答案比对。"""
    asked = ask_question(session_state_factory(), lesson)   # cells-q1 答案 B

    graded = grade_answer(asked.state, lesson, {"choice": "B"})

    assert _payload(graded) == {"result": "correct"}


def test_ask_question_keeps_chinese_readable(lesson: Lesson,
                                             session_state_factory) -> None:
    """回执用 ensure_ascii=False 编码，真实模型与日志都能直接读。"""
    result = ask_question(session_state_factory(), lesson)

    assert "细胞" in result.content


def test_ask_question_walks_course_order(lesson: Lesson,
                                         session_state_factory) -> None:
    state = session_state_factory()
    seen: list[str] = []
    for _ in range(len(lesson.questions)):
        result = ask_question(state, lesson)
        state = result.state
        seen.append(_payload(result)["id"])

    assert seen == list(_ids(lesson))


def test_ask_question_replaces_unanswered_pending_question(lesson: Lesson,
                                                           session_state_factory) -> None:
    state = session_state_factory(asked=("cells-q1", "cells-q2"),
                                  pending_question="cells-q1")
    result = ask_question(state, lesson)

    assert _payload(result)["id"] == "cells-q3"
    assert result.state.pending_question == "cells-q3"
    assert result.state.asked == ("cells-q1", "cells-q2", "cells-q3")


def test_ask_question_restarts_at_first_after_full_cycle(lesson: Lesson,
                                                         session_state_factory) -> None:
    asked = _ids(lesson)
    state = session_state_factory(asked=asked, pending_question=asked[-1])
    result = ask_question(state, lesson)

    assert _payload(result)["id"] == "cells-q1"
    assert result.state.asked == asked + ("cells-q1",)


def test_ask_question_keeps_rotating_after_restart(lesson: Lesson,
                                                   session_state_factory) -> None:
    """第 6 次应当是第二题：按课程顺序继续轮转，而不是永远停在第一题。"""
    state = session_state_factory(asked=_ids(lesson) + ("cells-q1",))

    assert _payload(ask_question(state, lesson))["id"] == "cells-q2"


def test_ask_question_appends_to_asked_without_resetting(lesson: Lesson,
                                                         session_state_factory) -> None:
    """`asked` 是本会话出过的题（按顺序、允许重复），不是「本轮题目」。"""
    state = session_state_factory()
    for _ in range(5):
        state = ask_question(state, lesson).state

    assert len(state.asked) == 5
    assert state.asked[:4] == _ids(lesson)
    assert state.asked[4] == "cells-q1"


def test_ask_question_leaves_counts_and_step_alone(lesson: Lesson,
                                                   session_state_factory) -> None:
    state = session_state_factory(step="practice", correct_count=2, wrong_count=1)
    new = ask_question(state, lesson).state

    assert new.step == "practice"
    assert (new.correct_count, new.wrong_count) == (2, 1)
    assert new.done is False


def test_ask_question_reports_lesson_without_questions(session_state_factory) -> None:
    empty = Lesson(id="empty", title="空题库", content="没有题", questions=())
    state = session_state_factory()

    result = ask_question(state, empty)

    assert _payload(result) == {"error": "no_questions"}
    assert result.state is state


# ------------------------------------------------------------ grade_answer


def test_grade_answer_correct_increments_correct_count(lesson: Lesson,
                                                       session_state_factory) -> None:
    state = session_state_factory(step="practice", pending_question="cells-q1")
    result = grade_answer(state, lesson, {"choice": "B"})

    assert _payload(result) == {"result": "correct"}
    assert (result.state.correct_count, result.state.wrong_count) == (1, 0)
    assert result.state.pending_question is None
    assert state.pending_question == "cells-q1"


def test_grade_answer_normalizes_choice(lesson: Lesson,
                                        session_state_factory) -> None:
    state = session_state_factory(pending_question="cells-q2")   # 答案 C
    result = grade_answer(state, lesson, {"choice": " c "})

    assert _payload(result)["result"] == "correct"
    assert result.state.correct_count == 1


def test_grade_answer_wrong_increments_wrong_count(lesson: Lesson,
                                                   session_state_factory) -> None:
    state = session_state_factory(pending_question="cells-q1")
    result = grade_answer(state, lesson, {"choice": "A"})

    assert _payload(result) == {"result": "wrong"}
    assert (result.state.correct_count, result.state.wrong_count) == (0, 1)
    assert result.state.pending_question is None


def test_grade_answer_without_pending_question_is_ignored(lesson: Lesson,
                                                          session_state_factory) -> None:
    state = session_state_factory(asked=("cells-q1",))
    result = grade_answer(state, lesson, {"choice": "B"})

    assert _payload(result) == {"result": "ignored", "reason": "no_pending_question"}
    assert result.state is state


@pytest.mark.parametrize("args", [
    None,
    {},
    {"choice": None},
    {"choice": 1},
    {"choice": ["A"]},
    {"choice": True},
    {"choice": ""},
    {"choice": "AB"},
    {"choice": "E"},
    {"choice": "1"},
])
def test_grade_answer_ignores_invalid_choice(lesson: Lesson, session_state_factory,
                                             args: dict[str, Any] | None) -> None:
    state = session_state_factory(step="practice", pending_question="cells-q1",
                                  asked=("cells-q1",))
    result = grade_answer(state, lesson, args)

    assert _payload(result) == {"result": "ignored", "reason": "invalid_choice"}
    assert result.state is state
    assert result.state.pending_question == "cells-q1"


def test_grade_answer_ignores_pending_question_outside_lesson(
        lesson: Lesson, session_state_factory) -> None:
    state = session_state_factory(pending_question="ghost")

    result = grade_answer(state, lesson, {"choice": "A"})

    assert _payload(result) == {"result": "ignored", "reason": "no_pending_question"}
    assert result.state is state


def test_grade_answer_ignores_invalid_question_data(session_state_factory) -> None:
    """课程的 answer 不是 A–D 时判不了分：不算错、不清待答题、不计分。"""
    broken = Lesson(
        id="broken", title="坏数据", content="",
        questions=(Question("broken-q1", "题干", ("甲", "乙", "丙", "丁"), "X"),),
    )
    state = session_state_factory(pending_question="broken-q1")

    result = grade_answer(state, broken, {"choice": "A"})

    assert _payload(result) == {"result": "ignored", "reason": "invalid_question_data"}
    assert result.state is state


def test_grade_answer_receipt_never_leaks_answer(lesson: Lesson,
                                                 session_state_factory) -> None:
    for choice in ("B", "A"):
        state = session_state_factory(pending_question="cells-q1")
        data = _payload(grade_answer(state, lesson, {"choice": choice}))

        assert set(data) == {"result"}
        assert data["result"] in {"correct", "wrong"}


def test_grade_answer_scored_receipt_carries_no_reason(lesson: Lesson,
                                                       session_state_factory) -> None:
    """reason 只在 ignored 时出现；答对/答错没有歧义，不加字段。"""
    for choice in ("B", "A"):
        state = session_state_factory(pending_question="cells-q1")

        assert "reason" not in _payload(grade_answer(state, lesson, {"choice": choice}))


def test_grade_answer_keeps_asked_history(lesson: Lesson,
                                          session_state_factory) -> None:
    asked = ("cells-q1", "cells-q2", "cells-q3")
    state = session_state_factory(pending_question="cells-q3", asked=asked)

    assert grade_answer(state, lesson, {"choice": "A"}).state.asked == asked


# ---------------------------------------------------------------- execute


def test_execute_dispatches_all_three_tools(lesson: Lesson,
                                            session_state_factory) -> None:
    state = session_state_factory()

    assert execute("explain", state, lesson).content == lesson.content

    asked = execute("ask_question", state, lesson)
    assert asked.state.pending_question == "cells-q1"

    graded = execute("grade_answer", asked.state, lesson, {"choice": "B"})
    assert _payload(graded) == {"result": "correct"}
    assert graded.state.correct_count == 1


def test_execute_rejects_unknown_tool(lesson: Lesson,
                                      session_state_factory) -> None:
    with pytest.raises(KeyError):
        execute("search_material", session_state_factory(), lesson)


def test_execute_tolerates_missing_args_for_grade_answer(
        lesson: Lesson, session_state_factory) -> None:
    state = session_state_factory(pending_question="cells-q1")

    result = execute("grade_answer", state, lesson)

    assert _payload(result) == {"result": "ignored", "reason": "invalid_choice"}
    assert result.state is state


def test_execute_ignores_extra_args_for_explain(lesson: Lesson,
                                                session_state_factory) -> None:
    state = session_state_factory()

    assert execute("explain", state, lesson, {"stray": "ignored"}).state is state
