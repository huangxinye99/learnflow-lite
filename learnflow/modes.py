"""学习方式配置的加载与校验。

``load_mode`` 接受已解析的 dict 或 JSON 文件路径，校验通过后返回不可变的 ``Mode``：
步骤按配置书写顺序排列，每步的规则也按书写顺序排列（第一条命中的生效）。

README「学习方式配置」列出的每一类不合法都在装载期抛 ``ModeConfigError``，
文案带步骤名——配置文件里最容易写错的就是步骤名与工具名。
校验分五层依次进行（顶层结构 → 每一步 → 每条规则 → 规则引用 → 图连通性），
顺序固定是为了同一份坏配置永远得到同一条报错，排查时不必猜是哪一层先挂。

报错用词分两层：配置内容说「对象」「列表」（README:112 的原话，面向写 JSON 的人），
``source`` 参数说「dict」（README:86 的原话，面向调用 Python 的人）。

README 没写死的两条口径锁在 ``tests/test_modes.py``：
- 步骤缺 ``tools`` / ``next`` 键按不合法处理，不静默补空列表（拼写错误不该变成终点步）；
- 计数阈值不与课程题目数比对（题目出完会按顺序重复出，阈值多大都可达）。

``Mode`` / ``Step`` / ``Rule`` 的字段名与语义由 ``tests/test_contracts.py`` 守着，
改名前先改 ``docs/decisions.md`` §2。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .llm import TOOL_SPECS

# 工具白名单直接取已提供文件的键，避免两处各写一份清单后漂移。
_ALLOWED_TOOLS = frozenset(TOOL_SPECS)

# 条件名按 README 列举顺序书写；成员判断用派生集合，避免把迭代顺序当语义用。
_CONDITION_NAMES = ("after_tool", "correct_count", "wrong_count")
_CONDITIONS = frozenset(_CONDITION_NAMES)
_COUNT_CONDITION_NAMES = ("correct_count", "wrong_count")
_COUNT_CONDITIONS = frozenset(_COUNT_CONDITION_NAMES)


class ModeConfigError(ValueError):
    """学习方式配置不合法。"""


@dataclass(frozen=True)
class Rule:
    """配置里一条推进规则：``condition`` 成立时进入 ``to``。

    三个字段合起来就是 README 里的一条 ``{"when": {...}, "to": "步骤名"}``；规则按
    书写顺序检查，第一条命中的生效，所以顺序有语义。

    Attributes:
        condition: 条件类型，取 ``after_tool`` / ``correct_count`` / ``wrong_count``，
            即 ``when`` 里唯一的键。
        value: 条件值，两种可能：``str`` 是工具名（``after_tool`` 时，必须在本步
            ``tools`` 里，否则永远命中不了）；``int`` 是正整数阈值 n（两个计数条件时，
            表示本步累计答对 / 答错至少 n 题）。二者由 ``condition`` 决定，扁平字段
            表达不出这种相关性，所以装载时按 condition 分别校验。
        to: 目标步骤名，必须是 ``Mode.steps`` 里已有的键；可以写自己（自环）。

    计数只由本步的 ``grade_answer`` 产生，且随进入新步骤清零，所以计数条件所在步骤
    必须有 ``grade_answer``。跨步骤保留的是「出过哪些题」（``SessionState.asked``）。
    """

    condition: str
    value: str | int
    to: str


@dataclass(frozen=True)
class Step:
    """学习方式里的一步：能用哪些工具，以及什么条件往下走。

    Attributes:
        name: 步骤名，即 ``Mode.steps`` 的键。
        tools: 本步模型可用的工具，配置顺序；空表示这一步不能调工具。
        next: 按顺序检查的推进规则；空表示终点。
    """

    name: str
    tools: tuple[str, ...]
    next: tuple[Rule, ...]


@dataclass(frozen=True)
class Mode:
    """一种学习方式：从 ``start`` 出发，按各步的 ``next`` 规则推进。

    Attributes:
        name: 学习方式名，``Engine.start_session`` 按它匹配 ``mode_name``。
        start: 起始步骤名，必须是 ``steps`` 的键。
        steps: 步骤名到步骤的映射，保留配置文件里的书写顺序。
    """

    name: str
    start: str
    steps: dict[str, Step]


def load_mode(source: dict | str | Path) -> Mode:
    """加载并校验学习方式配置。

    Args:
        source: 已解析的配置 dict，或指向 JSON 配置文件的路径。

    Returns:
        校验通过的不可变 ``Mode``；``steps`` 保留配置里的步骤顺序。

    Raises:
        ModeConfigError: 文件读不到、JSON 解析失败，或配置不符合 README
            「学习方式配置」的任何一条要求。
    """
    raw_config = _config_from_source(source)
    name, start, steps = _parse_mode(raw_config)
    _check_references(start, steps)
    _check_graph(start, steps)
    return Mode(name=name, start=start, steps=steps)


def _config_from_source(source: dict | str | Path) -> object:
    """把多态的 source 归一成还没校验的配置。

    文件入口的四种失败（读不到、解码失败、路径非法、JSON 不合法）都归一到
    ``ModeConfigError``；dict 入参原样返回，不复制也不修改，调用方可以复用同一份配置。
    """
    if isinstance(source, dict):
        # 只看不改：调用方可能拿同一份配置再交给别的 Engine。
        return source
    if not isinstance(source, (str, Path)):
        raise ModeConfigError(
            f"source 必须是 dict 或 JSON 文件路径，收到 {type(source).__name__}"
        )
    path = Path(source)
    try:
        # utf-8-sig：Windows 上手工保存的 JSON 常带 BOM，按 utf-8 会解析失败。
        text = path.read_text(encoding="utf-8-sig")
    # ValueError 覆盖 UnicodeDecodeError，以及「路径含 NUL」这类不抛 OSError 的失败。
    except (OSError, ValueError) as exc:
        raise ModeConfigError(f"读不到配置文件 {path}: {exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ModeConfigError(f"配置文件 {path} 不是合法 JSON: {exc}") from exc


def _parse_mode(raw_config: object) -> tuple[str, str, dict[str, Step]]:
    """校验顶层 name / start / steps，返回 (name, start, steps)。

    steps 按配置书写顺序排列，后面的引用检查与图检查都依赖这个顺序。
    """
    if not isinstance(raw_config, dict):
        raise ModeConfigError("配置顶层必须是对象")

    name = raw_config.get("name")
    if not isinstance(name, str) or name == "":
        raise ModeConfigError(f"配置 name 必须是非空字符串，收到 {name!r}")

    start = raw_config.get("start")
    if not isinstance(start, str):
        raise ModeConfigError(f"配置 start 必须是字符串，收到 {start!r}")

    raw_steps = raw_config.get("steps")
    if not isinstance(raw_steps, dict) or not raw_steps:
        raise ModeConfigError("配置 steps 必须是非空对象")
    # dict 保序：步骤顺序即配置里的书写顺序，CLI 与日志都依赖它稳定。
    steps = {
        step_name: _parse_step(step_name, raw_step)
        for step_name, raw_step in raw_steps.items()
    }

    # 忽略多余字段
    
    return name, start, steps


def _parse_step(step_name: object, raw_step: object) -> Step:
    """校验一步的 tools 与 next，返回不可变的 Step。

    tools 与规则的顺序都原样保留：前者是要传给模型的顺序，后者决定哪条规则先命中。
    """
    if not isinstance(step_name, str):
        raise ModeConfigError(f"步骤名必须是字符串，收到 {step_name!r}")
    if not isinstance(raw_step, dict):
        raise ModeConfigError(f"步骤 {step_name} 必须是对象")

    tools = _parse_tools(step_name, raw_step)
    if "next" not in raw_step:
        raise ModeConfigError(f"步骤 {step_name} 缺少 next")
    raw_rules = raw_step["next"]
    if not isinstance(raw_rules, (list, tuple)):
        raise ModeConfigError(f"步骤 {step_name} 的 next 必须是列表")

    # 规则顺序有语义（第一条命中的生效），所以需要保留顺序。
    rules = tuple(_parse_rule(step_name, tools, raw_rule) for raw_rule in raw_rules)
    return Step(name=step_name, tools=tools, next=rules)


def _parse_tools(step_name: str, raw_step: dict[str, object]) -> tuple[str, ...]:
    """校验并返回本步的工具白名单。

    未知工具在这里就拦下，不留到运行时让 Engine 抛 ``KeyError``——配置错误越早暴露越好。
    """
    if "tools" not in raw_step:
        raise ModeConfigError(f"步骤 {step_name} 缺少 tools")
    raw_tools = raw_step["tools"]
    if not isinstance(raw_tools, (list, tuple)):
        raise ModeConfigError(f"步骤 {step_name} 的 tools 必须是字符串列表")

    tools: list[str] = []
    for tool in raw_tools:
        if not isinstance(tool, str):
            raise ModeConfigError(f"步骤 {step_name} 的 tools 里有非字符串项 {tool!r}")
        if tool in tools:
            raise ModeConfigError(f"步骤 {step_name} 的 tools 里 {tool} 重复")
        if tool not in _ALLOWED_TOOLS:
            raise ModeConfigError(f"步骤 {step_name} 的 tools 里有未知工具 {tool!r}")
        tools.append(tool)
    return tuple(tools)


def _parse_rule(step_name: str, tools: tuple[str, ...], raw_rule: object) -> Rule:
    """把一条 ``{"when": {条件: 值}, "to": 步骤名}`` 解析成 Rule。

    ``when`` 必须恰好一个条件；值的合法性按条件类型分别判定，其中 ``after_tool`` 要
    对照本步 tools，所以 tools 作为参数传进来。
    """
    if not isinstance(raw_rule, dict):
        raise ModeConfigError(f"步骤 {step_name} 的 next 里有非对象规则 {raw_rule!r}")

    when = raw_rule.get("when")
    if not isinstance(when, dict):
        raise ModeConfigError(f"步骤 {step_name} 的规则缺少 when 对象")
    to = raw_rule.get("to")
    if not isinstance(to, str):
        raise ModeConfigError(f"步骤 {step_name} 的规则缺少 to 字符串")
    if len(when) != 1:
        raise ModeConfigError(
            f"步骤 {step_name} 的规则 when 必须恰好一个条件，收到 {list(when)}"
        )

    condition, value = next(iter(when.items()))
    if condition not in _CONDITIONS:
        raise ModeConfigError(f"步骤 {step_name} 的规则有未知条件 {condition!r}")

    if condition == "after_tool":
        # 指「本步刚执行了这个工具」，所以它必须在本步白名单里，否则永远命中不了。
        if not isinstance(value, str):
            raise ModeConfigError(
                f"步骤 {step_name} 的规则 after_tool={value!r} 必须是工具名"
            )
        if value not in tools:
            raise ModeConfigError(
                f"步骤 {step_name} 的规则 after_tool={value!r} 不在本步 tools 里"
            )
    elif condition in _COUNT_CONDITIONS:
        # 计数只由本步的 grade_answer 产生：bool 是 int 的子类，要单独排除
        # （README「学习方式配置」：true 不算整数）。
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ModeConfigError(
                f"步骤 {step_name} 的规则 {condition}={value!r} 必须是正整数"
            )
        if "grade_answer" not in tools:
            raise ModeConfigError(
                f"步骤 {step_name} 有 {condition} 条件，但 tools 里没有 grade_answer"
            )
    return Rule(condition=condition, value=value, to=to)


def _check_references(start: str, steps: dict[str, Step]) -> None:
    """确认起点与每条规则的目标都指向已解析的步骤。

    必须等所有步骤解析完再查：配置不要求被引用的步骤写在前面，向前引用是合法的。
    """
    if start not in steps:
        raise ModeConfigError(f"起点 {start} 不是 steps 里的步骤")
    for step_name, step in steps.items():
        for rule in step.next:
            if rule.to not in steps:
                raise ModeConfigError(
                    f"步骤 {step_name} 的规则 to={rule.to} 不是 steps 里的步骤"
                )


def _first_match_rules(step: Step) -> list[Rule]:
    """只保留可能成为「首条命中」的规则，供图检查建边。

    只比较条件本身，不模拟工具效果（如 grade_answer 需要待答题）：
    - after_tool：同一工具只留最前面一条；
    - 计数条件：计数每次 +1、命中即清零，到本步最小阈值时必有一条命中，
      所以每类只留「阈值最小者中最早的一条」。
    """
    min_threshold = {
        kind: min((r.value for r in step.next if r.condition == kind), default=None)
        for kind in ("correct_count", "wrong_count")
    }
    live: list[Rule] = []
    seen_tools: set[str] = set()
    count_kept: set[str] = set()
    for rule in step.next:
        if rule.condition == "after_tool":
            if rule.value in seen_tools:
                continue
            # 前面已经检验过了，这里直接转字符串
            seen_tools.add(str(rule.value))
        else:
            if rule.value != min_threshold[rule.condition] or rule.condition in count_kept:
                continue
            count_kept.add(rule.condition)
        live.append(rule)
    return live


def _check_graph(start: str, steps: dict[str, Step]) -> None:
    """两条连通性要求：起点走得到每一步，每一步也走得到某个终点。"""
    # 只建可能被命中的边：死规则（被前序规则永久遮蔽）不是出路，否则会把陷阱配置当成合法。
    forward: dict[str, list[str]] = {
        name: [rule.to for rule in _first_match_rules(step)]
        for name, step in steps.items()
    }

    # 按配置书写顺序列出违规步骤，不排序：用户对着配置文件从上往下就能找到那一步。
    reachable = _reachable_from((start,), forward)
    unreachable = [name for name in steps if name not in reachable]
    if unreachable:
        raise ModeConfigError(
            f"这些步骤从起点 {start} 走不到: {'、'.join(unreachable)}"
        )

    # 反图 + 从终点出发反推，等于「谁能走到终点」；迭代而非递归，长链不爆栈。
    reverse: dict[str, list[str]] = {name: [] for name in steps}
    for name, targets in forward.items():
        for target in targets:
            reverse[target].append(name)
    terminals = [name for name, step in steps.items() if not step.next]
    can_finish = _reachable_from(terminals, reverse)
    stuck = [name for name in steps if name not in can_finish]
    if stuck:
        raise ModeConfigError(f"这些步骤走不到任何终点: {'、'.join(stuck)}")


def _reachable_from(seeds: Iterable[str], edges: dict[str, list[str]]) -> set[str]:
    """从 seeds 出发沿 edges 能达到的全部节点（含 seeds 自身）。"""
    seen = set(seeds)
    stack = list(seen)
    while stack:
        for target in edges.get(stack.pop(), ()):
            if target not in seen:
                seen.add(target)
                stack.append(target)
    return seen
