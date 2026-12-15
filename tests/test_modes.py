"""学习方式配置加载与校验的用例。

只通过 ``load_mode`` 观察行为：不碰 ``Mode`` / ``Step`` / ``Rule`` 的内部实现，
逐条覆盖 README「学习方式配置」列出的不合法情形与合法边界。

每个不合法用例都对「dict」与「JSON 文件」两条入口各跑一次：两条入口必须给出
同样的结论，否则说明加载与校验有分叉。
"""
from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable

import pytest

from learnflow.modes import Mode, ModeConfigError, Rule, load_mode


def _assert_invalid(data, write_mode_file, match: str | None = None) -> None:
    """同一份配置，dict 入参与落盘后的文件入参都必须被拒。"""
    kwargs = {"match": match} if match else {}
    with pytest.raises(ModeConfigError, **kwargs):
        load_mode(data)
    with pytest.raises(ModeConfigError, **kwargs):
        load_mode(write_mode_file(data))


def _replace_steps(steps: dict) -> Callable[[dict], None]:
    """返回一个「整体换掉 steps」的 mutator，用来构造图连通性类的坏配置。"""
    def mutate(data: dict) -> None:
        data["steps"] = steps

    return mutate


# --------------------------------------------------------------- 合法配置

def test_loads_sample_course_mode(samples_dir) -> None:
    mode = load_mode(samples_dir / "modes" / "course.json")

    assert isinstance(mode, Mode)
    assert mode.name == "course"
    assert mode.start == "explain"
    assert list(mode.steps) == ["explain", "practice", "review", "done"]

    practice = mode.steps["practice"]
    assert practice.name == "practice"
    assert practice.tools == ("ask_question", "grade_answer")
    assert practice.next == (Rule(condition="correct_count", value=2, to="review"),)

    assert mode.steps["done"].tools == ()
    assert mode.steps["done"].next == ()


def test_pretest_keeps_rule_order(samples_dir) -> None:
    """规则顺序有语义（第一条命中的生效），必须按配置顺序保留。"""
    mode = load_mode(samples_dir / "modes" / "pretest.json")

    rules = mode.steps["pretest"].next
    assert [r.condition for r in rules] == ["wrong_count", "correct_count"]
    assert [r.value for r in rules] == [1, 2]
    assert [r.to for r in rules] == ["explain", "done"]


def test_path_and_dict_inputs_are_equivalent(samples_dir) -> None:
    path = samples_dir / "modes" / "course.json"
    from_path = load_mode(path)
    from_dict = load_mode(json.loads(path.read_text(encoding="utf-8")))
    assert from_path == from_dict


def test_file_and_dict_round_trip(mode_dict_factory, write_mode_file) -> None:
    data = mode_dict_factory()
    assert load_mode(write_mode_file(data)) == load_mode(data)


def test_single_terminal_step_is_valid() -> None:
    """起点本身可以是终点（README「学习方式配置」）。"""
    mode = load_mode({
        "name": "one",
        "start": "solo",
        "steps": {"solo": {"tools": [], "next": []}},
    })
    assert mode.steps["solo"].next == ()


def test_cycle_with_exit_is_valid() -> None:
    """允许有环，只要每一步都能走到某个终点。"""
    mode = load_mode({
        "name": "loop",
        "start": "a",
        "steps": {
            "a": {
                "tools": ["explain"],
                "next": [{"when": {"after_tool": "explain"}, "to": "b"}],
            },
            "b": {
                "tools": ["explain", "grade_answer"],
                "next": [
                    {"when": {"after_tool": "explain"}, "to": "a"},
                    {"when": {"correct_count": 1}, "to": "done"},
                    {"when": {"wrong_count": 1}, "to": "done"},
                ],
            },
            "done": {"tools": [], "next": []},
        },
    })
    assert list(mode.steps) == ["a", "b", "done"]


def test_self_loop_rule_is_valid() -> None:
    """规则指回自己也是环，只要该步还有别的出口。"""
    mode = load_mode({
        "name": "self",
        "start": "a",
        "steps": {
            "a": {
                "tools": ["explain", "grade_answer"],
                "next": [
                    {"when": {"after_tool": "explain"}, "to": "a"},
                    {"when": {"wrong_count": 1}, "to": "done"},
                ],
            },
            "done": {"tools": [], "next": []},
        },
    })
    assert mode.steps["a"].next[0].to == "a"


def test_unknown_fields_are_ignored(mode_dict_factory) -> None:
    """README「其他未列出的字段忽略」。"""
    data = mode_dict_factory()
    data["description"] = "一课一练"
    data["steps"]["explain"]["materials"] = {"scope": "lesson"}
    data["steps"]["practice"]["next"][0]["note"] = "老师可改"
    mode = load_mode(data)
    assert mode.name == "course"


def test_input_dict_is_not_mutated(mode_dict_factory) -> None:
    data = mode_dict_factory()
    snapshot = json.loads(json.dumps(data))
    load_mode(data)
    assert data == snapshot


def test_mode_is_frozen(mode_dict_factory) -> None:
    mode = load_mode(mode_dict_factory())
    with pytest.raises(dataclasses.FrozenInstanceError):
        mode.name = "other"  # type: ignore[misc]


def test_whitespace_name_is_accepted(mode_dict_factory) -> None:
    """README 只要求「非空字符串」，不额外 trim。"""
    assert load_mode(mode_dict_factory(name="  ")).name == "  "


def test_count_conditions_are_not_bounded_by_lesson_questions(mode_dict_factory) -> None:
    """计数条件不比对题目数：题目出完会从头重复出，阈值多大都可达。

    这条是防回归护栏：若有人在 load_mode 里加「阈值不得超过题目数」的校验，
    样例课程只有 4 题，这里会立刻红。
    """
    data = mode_dict_factory()
    data["steps"]["practice"]["next"] = [{"when": {"correct_count": 10}, "to": "done"}]
    mode = load_mode(data)
    assert mode.steps["practice"].next[0].value == 10
    assert mode.steps["practice"].next[0].condition == "correct_count"


def test_high_threshold_with_single_question_style_config_is_valid(mode_dict_factory) -> None:
    data = mode_dict_factory()
    data["steps"]["practice"]["next"] = [
        {"when": {"wrong_count": 99}, "to": "explain"},
        {"when": {"correct_count": 3}, "to": "done"},
    ]
    mode = load_mode(data)
    assert [r.value for r in mode.steps["practice"].next] == [99, 3]


# ------------------------------------------------------------- 不合法配置

INVALID_CASES = [
    # --- 顶层结构 ---
    pytest.param(lambda d: d.pop("name"), id="name-missing"),
    pytest.param(lambda d: d.update(name=""), id="name-empty"),
    pytest.param(lambda d: d.update(name=7), id="name-not-string"),
    pytest.param(lambda d: d.pop("start"), id="start-missing"),
    pytest.param(lambda d: d.update(start=7), id="start-not-string"),
    pytest.param(lambda d: d.pop("steps"), id="steps-missing"),
    pytest.param(lambda d: d.update(steps={}), id="steps-empty"),
    pytest.param(lambda d: d.update(steps=["explain"]), id="steps-not-object"),
    # --- 每一步 ---
    pytest.param(lambda d: d["steps"].update(explain=["explain"]), id="step-not-object"),
    pytest.param(lambda d: d["steps"]["explain"].pop("tools"), id="tools-missing"),
    pytest.param(lambda d: d["steps"]["explain"].update(tools="explain"), id="tools-not-list"),
    pytest.param(lambda d: d["steps"]["explain"].update(tools=["explain", 5]),
                 id="tools-item-not-string"),
    pytest.param(lambda d: d["steps"]["explain"].update(tools=["explain", "explain"]),
                 id="tools-duplicate"),
    pytest.param(lambda d: d["steps"]["explain"].update(tools=["quiz"]), id="tools-unknown"),
    pytest.param(lambda d: d["steps"]["done"].pop("next"), id="next-missing"),
    pytest.param(lambda d: d["steps"]["explain"].update(next={"a": 1}), id="next-not-list"),
    pytest.param(lambda d: d["steps"]["explain"].update(next=[1]), id="rule-not-object"),
    pytest.param(lambda d: d["steps"]["explain"].update(next=[{"to": "practice"}]),
                 id="rule-when-missing"),
    pytest.param(lambda d: d["steps"]["explain"].update(
        next=[{"when": [{"after_tool": "explain"}], "to": "practice"}]),
        id="rule-when-not-object"),
    pytest.param(lambda d: d["steps"]["explain"].update(
        next=[{"when": {"after_tool": "explain"}, "to": 7}]),
        id="rule-to-not-string"),
    pytest.param(lambda d: d["steps"]["explain"].update(next=[{"when": {"after_tool": "explain"}}]),
                 id="rule-to-missing"),
    # --- when 的条件 ---
    pytest.param(lambda d: d["steps"]["explain"].update(
        next=[{"when": {}, "to": "practice"}]),
        id="when-empty"),
    pytest.param(lambda d: d["steps"]["practice"].update(
        next=[{"when": {"correct_count": 1, "wrong_count": 1}, "to": "done"}]),
        id="when-two-conditions"),
    pytest.param(lambda d: d["steps"]["practice"].update(
        next=[{"when": {"ask_policy": "always"}, "to": "done"}]),
        id="when-unknown-condition"),
    pytest.param(lambda d: d["steps"]["explain"].update(
        next=[{"when": {"after_tool": "ask_question"}, "to": "practice"}]),
        id="after-tool-not-in-tools"),
    pytest.param(lambda d: d["steps"]["explain"].update(
        next=[{"when": {"after_tool": 5}, "to": "practice"}]),
        id="after-tool-not-string"),
    # --- 计数条件 ---
    pytest.param(lambda d: d["steps"]["practice"].update(
        next=[{"when": {"correct_count": 0}, "to": "done"}]),
        id="count-zero"),
    pytest.param(lambda d: d["steps"]["practice"].update(
        next=[{"when": {"wrong_count": -1}, "to": "done"}]),
        id="count-negative"),
    pytest.param(lambda d: d["steps"]["practice"].update(
        next=[{"when": {"correct_count": True}, "to": "done"}]),
        id="count-true-is-not-int"),
    pytest.param(lambda d: d["steps"]["practice"].update(
        next=[{"when": {"correct_count": 1.5}, "to": "done"}]),
        id="count-float"),
    pytest.param(lambda d: d["steps"]["practice"].update(
        next=[{"when": {"correct_count": "2"}, "to": "done"}]),
        id="count-string"),
    pytest.param(lambda d: d["steps"]["practice"].update(
        tools=["ask_question"], next=[{"when": {"correct_count": 1}, "to": "done"}]),
        id="count-without-grade-answer"),
    # --- 引用 ---
    pytest.param(lambda d: d.update(start="nope"), id="start-not-a-step"),
    pytest.param(lambda d: d["steps"]["practice"].update(
        next=[{"when": {"correct_count": 1}, "to": "nowhere"}]),
        id="rule-to-not-a-step"),
    # --- 图 ---
    pytest.param(lambda d: d["steps"].update({"orphan": {"tools": [], "next": []}}),
                 id="unreachable-step"),
    pytest.param(_replace_steps({
        "a": {"tools": ["explain"],
              "next": [{"when": {"after_tool": "explain"}, "to": "b"}]},
        "b": {"tools": ["explain"],
              "next": [{"when": {"after_tool": "explain"}, "to": "a"}]},
    }), id="no-terminal-step"),
    pytest.param(_replace_steps({
        "a": {"tools": ["explain"],
              "next": [{"when": {"after_tool": "explain"}, "to": "b"}]},
        "b": {"tools": [], "next": []},
        "c": {"tools": [],
              "next": [{"when": {"after_tool": "explain"}, "to": "b"}]},
    }), id="unreachable-and-trapped"),
]


@pytest.mark.parametrize("mutate", INVALID_CASES)
def test_invalid_config_raises(mutate, mode_dict_factory, write_mode_file) -> None:
    data = mode_dict_factory()
    mutate(data)
    _assert_invalid(data, write_mode_file)


def test_step_that_cannot_reach_terminal_raises(mode_dict_factory, write_mode_file) -> None:
    """所有步骤都能从起点走到，但其中一步进得去出不来（只有自环）。"""
    data = mode_dict_factory()
    data["steps"] = {
        "explain": {
            "tools": ["explain"],
            "next": [{"when": {"after_tool": "explain"}, "to": "trap"}],
        },
        "trap": {
            "tools": ["explain"],
            "next": [{"when": {"after_tool": "explain"}, "to": "trap"}],
        },
        "done": {"tools": [], "next": []},
    }
    data["start"] = "explain"
    _assert_invalid(data, write_mode_file)


# ------------------------------------------------- 死规则不参与图检查

def _trap_steps() -> dict:
    """面试 session 里的 trap：两条同条件的 after_tool，后一条永远轮不到。"""
    return {
        "s": {
            "tools": ["explain"],
            "next": [
                {"when": {"after_tool": "explain"}, "to": "s"},
                {"when": {"after_tool": "explain"}, "to": "done"},
            ],
        },
        "done": {"tools": [], "next": []},
    }


def test_shadowed_after_tool_rule_does_not_count_as_exit(
    mode_dict_factory, write_mode_file
) -> None:
    """后一条同条件 after_tool 被前一条永久遮蔽，done 不能当成可达出口。"""
    data = mode_dict_factory(start="s", steps=_trap_steps())
    _assert_invalid(data, write_mode_file, match="done")


@pytest.mark.parametrize("rules", [
    pytest.param([
        {"when": {"correct_count": 2}, "to": "other"},
        {"when": {"correct_count": 1}, "to": "done"},
    ], id="higher-threshold-in-front"),
    pytest.param([
        {"when": {"correct_count": 1}, "to": "done"},
        {"when": {"correct_count": 2}, "to": "other"},
    ], id="higher-threshold-behind"),
])
def test_shadowed_higher_threshold_is_dead(
    rules, mode_dict_factory, write_mode_file
) -> None:
    """计数到最小阈值 1 时必有规则命中并清零，阈值 2→other 永远等不到。"""
    data = mode_dict_factory(
        start="s",
        steps={
            "s": {"tools": ["ask_question", "grade_answer"], "next": rules},
            "other": {"tools": [], "next": []},
            "done": {"tools": [], "next": []},
        },
    )
    _assert_invalid(data, write_mode_file, match="other")


def test_duplicate_after_tool_rule_to_same_target_is_valid(mode_dict_factory) -> None:
    """重复的死规则不影响判断；目标仍可达时通过，且规则原样保留。"""
    data = mode_dict_factory(
        start="s",
        steps={
            "s": {
                "tools": ["explain"],
                "next": [
                    {"when": {"after_tool": "explain"}, "to": "done"},
                    {"when": {"after_tool": "explain"}, "to": "done"},
                ],
            },
            "done": {"tools": [], "next": []},
        },
    )
    mode = load_mode(data)
    assert len(mode.steps["s"].next) == 2


def test_different_after_tool_tools_are_both_live(mode_dict_factory) -> None:
    data = mode_dict_factory(
        start="s",
        steps={
            "s": {
                "tools": ["explain", "ask_question"],
                "next": [
                    {"when": {"after_tool": "explain"}, "to": "a"},
                    {"when": {"after_tool": "ask_question"}, "to": "b"},
                ],
            },
            "a": {"tools": [], "next": []},
            "b": {"tools": [], "next": []},
        },
    )
    mode = load_mode(data)
    assert list(mode.steps) == ["s", "a", "b"]


def test_cycle_with_live_exit_remains_valid(mode_dict_factory) -> None:
    """自环 + 一条死出口 + 一条活出口：死边不影响判断，仍合法。"""
    data = mode_dict_factory(
        start="s",
        steps={
            "s": {
                "tools": ["explain", "ask_question"],
                "next": [
                    {"when": {"after_tool": "explain"}, "to": "s"},
                    {"when": {"after_tool": "explain"}, "to": "done"},
                    {"when": {"after_tool": "ask_question"}, "to": "done"},
                ],
            },
            "done": {"tools": [], "next": []},
        },
    )
    mode = load_mode(data)
    assert list(mode.steps) == ["s", "done"]


# ------------------------------------------------------- 文件与类型入口

def test_missing_file_raises(tmp_path) -> None:
    with pytest.raises(ModeConfigError):
        load_mode(tmp_path / "nope.json")


def test_directory_path_raises(tmp_path) -> None:
    with pytest.raises(ModeConfigError):
        load_mode(tmp_path)


def test_path_with_null_byte_raises() -> None:
    """路径含 NUL 时 read_text 抛的是 ValueError 而非 OSError，也必须归一到 ModeConfigError。"""
    with pytest.raises(ModeConfigError):
        load_mode("a\x00b.json")


def test_bad_json_raises(write_mode_file) -> None:
    with pytest.raises(ModeConfigError):
        load_mode(write_mode_file("{ not json", name="bad.json"))


@pytest.mark.parametrize("payload", ["[]", '"text"', "42", "null"])
def test_non_object_json_raises(payload, write_mode_file) -> None:
    with pytest.raises(ModeConfigError):
        load_mode(write_mode_file(payload, name="bad.json"))


@pytest.mark.parametrize("source", [None, 42, 3.5, [], ["name"]])
def test_unsupported_source_type_raises(source) -> None:
    with pytest.raises(ModeConfigError):
        load_mode(source)


def test_mode_config_error_is_value_error() -> None:
    assert issubclass(ModeConfigError, ValueError)
    with pytest.raises(ValueError):
        load_mode({})


def test_error_message_locates_the_offending_step(mode_dict_factory) -> None:
    data = mode_dict_factory()
    data["steps"]["practice"]["next"] = [{"when": {"correct_count": 1}, "to": "nowhere"}]
    with pytest.raises(ModeConfigError, match="practice"):
        load_mode(data)
