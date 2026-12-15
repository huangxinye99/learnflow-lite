"""契约守卫：只断言 WP0 冻结的名字与默认值，不测任何行为实现。"""
from __future__ import annotations

import dataclasses
import inspect

import pytest

from learnflow import engine as engine_mod
from learnflow import modes as modes_mod
from learnflow import session_store
from learnflow import tools as tools_mod
from learnflow.llm import TOOL_SPECS


def _params(func) -> dict[str, inspect.Parameter]:
    return dict(inspect.signature(func).parameters)


def _names(func) -> list[str]:
    return list(inspect.signature(func).parameters)


def test_engine_public_api_is_frozen() -> None:
    init = _params(engine_mod.Engine.__init__)
    assert list(init) == ["self", "db_path", "course", "modes", "llm", "clock", "max_tool_rounds"]
    assert init["max_tool_rounds"].default == 4

    assert _names(engine_mod.Engine.start_session) == ["self", "student_id", "lesson_id", "mode_name"]
    assert _names(engine_mod.Engine.state) == ["self", "session_id"]
    assert _names(engine_mod.Engine.history) == ["self", "session_id"]

    handle = _params(engine_mod.Engine.handle_message)
    assert list(handle) == ["self", "session_id", "text", "client_msg_id"]
    assert handle["client_msg_id"].default is None


def test_engine_private_split_points_exist() -> None:
    for name in ("_session_lock", "_lookup_reply", "_run_llm", "_run_turn",
                 "_build_messages", "_tools_for", "_execute_tool", "_advance"):
        assert callable(getattr(engine_mod.Engine, name)), name


def test_engine_failure_types_are_frozen() -> None:
    assert issubclass(engine_mod.TurnFailed, Exception)
    fields = [f.name for f in dataclasses.fields(engine_mod.TurnRecord)]
    assert fields == ["reply", "state", "messages"]


def test_session_store_api_is_frozen() -> None:
    for name in ("close", "create_session", "get_session", "commit_turn",
                 "get_messages", "get_reply", "session_lock"):
        assert callable(getattr(session_store.SessionStore, name)), name
    assert callable(session_store.SessionLock.refresh)
    assert isinstance(inspect.getattr_static(session_store.SessionLock, "version"), property)
    assert issubclass(session_store.LockLost, RuntimeError)

    init = _params(session_store.SessionStore.__init__)
    assert list(init) == ["self", "path", "lease_seconds"]
    assert init["lease_seconds"].kind is inspect.Parameter.KEYWORD_ONLY
    assert init["lease_seconds"].default == session_store.LEASE_SECONDS

    assert _names(session_store.SessionStore.create_session) == ["self", "state"]
    assert _names(session_store.SessionStore.get_session) == ["self", "session_id"]

    commit = _params(session_store.SessionStore.commit_turn)
    assert list(commit) == ["self", "state", "messages", "client_msg_id", "reply", "lock"]
    assert commit["lock"].kind is inspect.Parameter.KEYWORD_ONLY
    assert commit["lock"].default is inspect.Parameter.empty

    messages = _params(session_store.SessionStore.get_messages)
    assert list(messages) == ["self", "session_id", "limit"]
    assert messages["limit"].default is None

    assert _names(session_store.SessionStore.get_reply) == ["self", "session_id", "client_msg_id"]

    lock = _params(session_store.SessionStore.session_lock)
    assert list(lock) == ["self", "session_id", "timeout"]
    assert lock["timeout"].kind is inspect.Parameter.KEYWORD_ONLY
    assert lock["timeout"].default is None


def test_tools_api_is_frozen() -> None:
    fields = [f.name for f in dataclasses.fields(tools_mod.ToolResult)]
    assert fields == ["content", "state"]
    assert tools_mod.CHOICE_LETTERS == "ABCD"

    assert _names(tools_mod.explain) == ["state", "lesson"]
    assert _names(tools_mod.ask_question) == ["state", "lesson"]
    assert _names(tools_mod.grade_answer) == ["state", "lesson", "args"]
    assert _names(tools_mod.execute) == ["name", "state", "lesson", "args"]
    assert _params(tools_mod.grade_answer)["args"].default is None
    assert _params(tools_mod.execute)["args"].default is None


def test_modes_read_surface_is_frozen() -> None:
    assert _names(modes_mod.load_mode) == ["source"]
    assert issubclass(modes_mod.ModeConfigError, ValueError)
    assert [f.name for f in dataclasses.fields(modes_mod.Mode)] == ["name", "start", "steps"]
    assert [f.name for f in dataclasses.fields(modes_mod.Step)] == ["name", "tools", "next"]
    assert [f.name for f in dataclasses.fields(modes_mod.Rule)] == ["condition", "value", "to"]


def test_provided_tool_specs_are_intact() -> None:
    assert set(TOOL_SPECS) == {"explain", "ask_question", "grade_answer"}


@pytest.mark.parametrize("fixture_name", [
    "repo_root", "samples_dir", "clock", "fixed_clock", "step_clock", "clock_factory",
    "course", "course_dict", "lesson", "db_path", "make_llm",
    "mode_dict_factory", "write_mode_file", "session_state_factory",
])
def test_conftest_fixtures_are_available(fixture_name: str, request) -> None:
    assert request.getfixturevalue(fixture_name) is not None
