"""命令行入口：把 `python -m learnflow` 的四个子命令接到 Engine 上

输出格式是 README「命令行」没写死、由本文件定的口径，已锁在 tests/test_cli.py：
- `start` 只打会话 ID 一行；
- `say` 先打回复正文（可能为空、可能多行），空一行再打 `[step: 步骤名]`，终点步追加 ` [done]`；
- `state` 每字段一行，键名与 SessionState 字段同名，空值打 `-`，bool 打 `true`/`false`；
- `history` 一条消息一行：`[ISO 时间] student|assistant: 正文`。

退出码同样由 tests/test_cli.py 锁住：成功 0，运行时错误 1（错误写 stderr，一行、不带
traceback），参数错误 2（argparse 负责）。装载顺序是模型 → 课程 → 学习方式 → 引擎，
所以 `--llm qwen` 缺 key 时不会先建库。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .clock import SystemClock
from .engine import Engine, TurnFailed
from .llm import DemoLLM, LLMClient, LLMError, QwenLLM
from .modes import Mode, ModeConfigError, load_mode
from .models import Course, Message, Reply, SessionState

DEFAULT_DB = "learnflow.db"
DEFAULT_COURSE = "samples/cell_biology.json"
DEFAULT_MODES = "samples/modes"
DEFAULT_LLM = "demo"
LLM_CHOICES = ("demo", "qwen")

EXIT_OK = 0
EXIT_ERROR = 1


class _CliError(Exception):
    """已经能直接给用户看的一句话错误；`main` 负责写 stderr 并返回退出码 1。"""


def main(argv: list[str] | None = None) -> int:
    """解析命令行、执行子命令并返回退出码。

    Args:
        argv: 参数列表；None 表示取 sys.argv[1:]。

    Returns:
        0 成功；1 运行时错误（已写 stderr）。

    Raises:
        SystemExit: 参数错误由 argparse 抛出（退出码 2）；--help 时为 0。
    """
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except _CliError as err:
        return _fail(str(err))
    # 装载阶段的文件错误已在上游翻成 _CliError，能走到这里的 OSError 基本只剩建库/写库失败
    except OSError as err:
        return _fail(f"数据库操作失败：{err}")
    # 兜底：这里已经是进程最外层，内部异常不许以 traceback 形式甩给用户（README「命令行」）
    except Exception as err:  # noqa: BLE001
        return _fail(f"内部错误：{_format_error(err)}")


def build_parser() -> argparse.ArgumentParser:
    """构造参数解析器；默认值与子命令见 README「命令行」一节。"""
    parser = argparse.ArgumentParser(
        prog="python -m learnflow",
        description="按一种学习方式配置驱动一节课。",
    )
    parser.add_argument("--db", default=DEFAULT_DB, metavar="PATH",
                        help=f"状态库路径（默认 {DEFAULT_DB}）")
    parser.add_argument("--course", default=DEFAULT_COURSE, metavar="FILE",
                        help=f"课程 JSON 文件（默认 {DEFAULT_COURSE}）")
    parser.add_argument("--modes", default=DEFAULT_MODES, metavar="DIR",
                        help=f"学习方式目录，每个 *.json 一种方式（默认 {DEFAULT_MODES}）")
    parser.add_argument("--llm", choices=LLM_CHOICES, default=DEFAULT_LLM,
                        help="模型：demo 离线假模型，qwen 需要 DASHSCOPE_API_KEY（默认 demo）")

    commands = parser.add_subparsers(dest="command", required=True, metavar="命令")

    start = commands.add_parser("start", help="新建会话，输出会话 ID")
    start.add_argument("student", metavar="STUDENT")
    start.add_argument("lesson_id", metavar="LESSON_ID")
    start.add_argument("mode", metavar="MODE")

    say = commands.add_parser("say", help="处理学生的一句话，输出回复和当前步骤")
    say.add_argument("session_id", metavar="SESSION_ID")
    say.add_argument("text", metavar="TEXT")

    state = commands.add_parser("state", help="输出会话状态")
    state.add_argument("session_id", metavar="SESSION_ID")

    history = commands.add_parser("history", help="输出会话历史")
    history.add_argument("session_id", metavar="SESSION_ID")

    return parser


# ---- 装载：把命令行的路径变成引擎要的对象，失败在这里翻成一句话 ----

def _build_llm(name: str) -> LLMClient:
    if name == "qwen":
        try:
            return QwenLLM()
        except LLMError as err:
            # 缺 key 是环境问题不是程序错：原文（缺哪个变量）比堆栈有用
            raise _CliError(str(err)) from err
    return DemoLLM()


def _load_course(path: str) -> Course:
    file = Path(path)
    if not file.is_file():
        raise _CliError(f"课程文件不存在：{path}")
    # Course.load 是已提供代码，不把文件错误归一成别的类型，所以这里必须分类
    try:
        return Course.load(file)
    except OSError as err:
        raise _CliError(f"课程文件读不到：{path}（{err}）") from err
    # 解析失败与缺字段是两类事：前者多是手改坏了 JSON，后者是文件结构不对，分开报才知道去改哪
    except json.JSONDecodeError as err:
        raise _CliError(f"课程文件不是合法 JSON：{path}（{err}）") from err
    except (KeyError, TypeError, ValueError) as err:
        raise _CliError(f"课程文件格式不对：{path}（{err}）") from err


def _load_modes(path: str) -> dict[str, Mode]:
    root = Path(path)
    if not root.is_dir():
        raise _CliError(f"学习方式目录不存在或不是目录：{path}")
    # 排序让报错顺序与重复名判定都不依赖文件系统的返回次序
    files = sorted(root.glob("*.json"))
    if not files:
        raise _CliError(f"学习方式目录里没有 *.json：{path}")

    modes: dict[str, Mode] = {}
    declared_in: dict[str, Path] = {}
    for file in files:
        # 只有一支 except：load_mode 把「读不到 / JSON 坏了 / 路径非法」全部归一成 ModeConfigError
        try:
            mode = load_mode(file)
        except ModeConfigError as err:
            raise _CliError(f"学习方式配置不合法（{file.name}）：{err}") from err
        # 同名静默覆盖会让换个文件就悄悄改行为，这里直接拒绝
        if mode.name in modes:
            raise _CliError(
                f"学习方式名重复：{mode.name}（{declared_in[mode.name].name}、{file.name}）")
        modes[mode.name] = mode
        declared_in[mode.name] = file
    return modes


# ---- 命令：一个子命令一个函数；只服务它的格式化函数紧贴其后 ----

def _cmd_start(engine: Engine, args: argparse.Namespace) -> int:
    try:
        session_id = engine.start_session(args.student, args.lesson_id, args.mode)
    # KeyError 只带键名，分不清是课还是方式，两个都说才不至于让人猜
    except KeyError as err:
        raise _CliError(f"课程或学习方式不存在：{_missing_key(err)}") from err
    print(session_id)
    return EXIT_OK


def _cmd_say(engine: Engine, args: argparse.Namespace) -> int:
    try:
        reply = engine.handle_message(args.session_id, args.text)
    except KeyError as err:
        raise _CliError(f"会话不存在：{_missing_key(err)}") from err
    # TurnFailed 是引擎唯一的失败出口；LLMError 兜一层，防止别处直接把模型异常漏出来
    except (TurnFailed, LLMError) as err:
        raise _CliError(f"模型调用失败，这句话没有保存：{err}") from err
    print(_format_reply(reply))
    return EXIT_OK


def _format_reply(reply: Reply) -> str:
    status = f"[step: {reply.step}]"
    if reply.done:
        status += " [done]"
    # 方括号把状态行和回复正文分开：回复可能多行、也可能是空串
    return f"{reply.text}\n\n{status}" if reply.text else status


def _cmd_state(engine: Engine, args: argparse.Namespace) -> int:
    try:
        state = engine.state(args.session_id)
    except KeyError as err:
        raise _CliError(f"会话不存在：{_missing_key(err)}") from err
    print(_format_state(state))
    return EXIT_OK


def _format_state(state: SessionState) -> str:
    rows = (
        ("session_id", state.session_id),
        ("student_id", state.student_id),
        ("lesson_id", state.lesson_id),
        ("mode", state.mode),
        ("step", state.step),
        ("done", "true" if state.done else "false"),
        ("correct_count", state.correct_count),
        ("wrong_count", state.wrong_count),
        ("pending_question", state.pending_question or "-"),
        ("asked", ",".join(state.asked) or "-"),
    )
    return "\n".join(f"{key}: {value}" for key, value in rows)


def _cmd_history(engine: Engine, args: argparse.Namespace) -> int:
    try:
        messages = engine.history(args.session_id)
    except KeyError as err:
        raise _CliError(f"会话不存在：{_missing_key(err)}") from err
    for message in messages:
        print(_format_message(message))
    return EXIT_OK


def _format_message(message: Message) -> str:
    return f"[{message.at.isoformat()}] {message.role}: {message.text}"


# ---- 分发与编排：表选命令，_run 开引擎并收尾；表紧挨唯一使用者 _run（docs/conventions.md §三）----

# 键就是 argparse 的子命令名（dest="command"）；新增命令要同时在这里登记
_COMMANDS = {
    "start": _cmd_start,
    "say": _cmd_say,
    "state": _cmd_state,
    "history": _cmd_history,
}


def _run(args: argparse.Namespace) -> int:
    # 先建模型：--llm qwen 缺 key 要立刻失败，不该先建库、读课程
    llm = _build_llm(args.llm)
    course = _load_course(args.course)
    modes = _load_modes(args.modes)
    engine = Engine(args.db, course, modes, llm, SystemClock())
    try:
        return _COMMANDS[args.command](engine, args)
    # close 幂等（docs/decisions.md §3.4）：命令失败也要收尾
    finally:
        engine.close()


# ---- 共用输出工具：被多个命令或 main 使用，集中放在底部 ----

def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return EXIT_ERROR


def _format_error(err: BaseException) -> str:
    """把异常压成一行（类型名 + 消息）；没有消息时不留悬空的冒号。"""
    text = str(err)
    return f"{type(err).__name__}: {text}" if text else type(err).__name__


def _missing_key(err: KeyError) -> str:
    """KeyError 只带键名，直接 str() 会多一层引号。"""
    return str(err.args[0]) if err.args else ""
