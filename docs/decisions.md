# WP0 接口与口径约定

> 权威顺序：`README.md` > 本文件 > `DESIGN.md`。本文件只记 README 未写清的细节与冻结契约，不复述 `AGENTS.md` §4 的结论。

「口径」指对 README 没写清、写得能两解或与 DESIGN 冲突处的唯一约定；改口径等于改接口，必须同步通知所有在跑的会话。

## 1. 属主与改动规则

| 文件 | 属主 | 规则 |
|---|---|---|
| `learnflow/session_store.py` | WP2 | 接口冻结，实现自填 |
| `learnflow/tools.py` | WP3 | 接口冻结，实现自填 |
| `learnflow/engine.py` | WP4 | 独占；WP5 只补锁/幂等/回滚 |
| `learnflow/modes.py` | WP1 | 字段可加，名字与语义不可改 |
| `learnflow/cli.py` | WP6 | 独占 |
| `tests/conftest.py` | WP0 | 只许追加，不得改名或删除 |
| `tests/test_contracts.py` | WP0 | WP 增删接口时同步改 |
| 本文件 | WP0 | 变更只追加第 7 节一行 |

## 2. 冻结接口

签名的唯一来源是源码；本文件只记语义。改名或改默认值前先改这里，并通知所有在跑的会话。

- `learnflow/session_store.py`：`SessionStore` 的 `close` / `create_session` / `get_session` / `commit_turn` / `get_messages` / `get_reply` / `session_lock`，`SessionLock.version`（只读属性）与 `SessionLock.refresh`。
- `SessionStore(path, *, lease_seconds)`；`commit_turn(..., *, lock)`；锁被抢走抛内部 `LockLost(RuntimeError)`。
- `learnflow/tools.py`：`ToolResult(content, state)`、`CHOICE_LETTERS`（选项字母唯一来源，值 `"ABCD"`）、`explain` / `ask_question` / `grade_answer` / `execute`。
- `learnflow/engine.py`：`Engine` 的 6 个公共方法、`TurnFailed`、`TurnRecord(reply, state, messages)`。
- `engine.py` 私有分工点：WP5 不得改名 `_session_lock` / `_lookup_reply` / `_run_llm`；WP4 可自由增删其余私有方法。
- `modes.py` 读取面：`Mode(name, start, steps)`、`Step(name, tools, next)`、`Rule(condition, value, to)`。

## 3. 行为口径

### 3.1 回合与轮数

| 细节 | 裁决 |
|---|---|
| `max_tool_rounds` | 数模型调用次数，不是工具个数 |
| 合法取值 | `int >= 1`；`bool` 视为非法，抛 `ValueError` |
| 每次调模型的 `tools` | 用当时的步骤白名单，配置顺序 |
| 空文本 | 允许，直接作为 `Reply.text`，不重试 |
| 一次返回多个调用 | 按顺序处理，逐个按当时步骤判越权 |
| `Reply.done` | 等于处理完后步骤的 `next` 为空 |

### 3.2 工具

| 细节 | 裁决 |
|---|---|
| `explain` 结果 | `lesson.content` 原文 |
| 出题顺序 | 课程顺序里第一个不在 `asked` 的题 |
| 题都出过 | 从第一题重新开始，`asked` 允许重复 |
| 待答题替换 | 新题直接替换之前未答的题 |
| 出题结果格式 | `{"id","prompt","options"}`，选项带 `A. `–`D. ` 前缀，无 `answer` |
| `choice` 规整 | 去首尾空白、转大写后须为 A–D |
| 判分结果格式 | `{"result":"correct"}` 或 `{"result":"wrong"}`，不带 `reason` |
| 判分无效 | `{"result":"ignored","reason":...}`；`reason` 为 `no_pending_question` 或 `invalid_choice`，状态不变、待答题保留 |
| 拒绝回执 | `{"error":"tool_not_allowed","name","step"}` |
| 拒绝也要回 | 一条同 `tool_call_id` 的 `role="tool"` 消息 |
| 出题轮转 | 全部出过后取末题的下一题继续轮转；`asked` 只追加、不清空 |
| 该课没有题目 | `ask_question` 回 `{"error":"no_questions"}`，状态不变 |
| 选项呈现 | system prompt 须写明选项已带 `A. `–`D. ` 前缀、按原顺序呈现，不得重排 |
| 学生作答 | 用字母 A–D；`grade_answer` 只收 A–D |
| 课程答案非法 | `answer` 不是 A–D 时回 `{"result":"ignored","reason":"invalid_question_data"}`，不计数、待答题保留 |

### 3.3 步骤推进

| 细节 | 裁决 |
|---|---|
| 判定时机 | 每执行一个工具后，按当前步骤 `next` 顺序判定 |
| 被拒绝的调用 | 不触发判定 |
| `after_tool` | 指刚执行的那个工具 |
| 计数条件 | `correct_count >= n` 或 `wrong_count >= n` |
| 命中后 | 不再看后面的规则 |
| 命中后计数 | 清零；即使 `to` 等于当前步骤 |
| 命中后待答题 | 清空 |
| `asked` | 跨步骤保留，不清零（README「计数跨步骤累计」） |

### 3.4 状态与历史

| 细节 | 裁决 |
|---|---|
| 计数范围 | `correct_count`/`wrong_count` 只在当前步骤内累计 |
| 落库内容 | 只有 student / assistant 两条文本历史 |
| 工具回执 | 只存在于当轮消息，不落库 |
| 时间戳 | 学生取开始处理、回复取处理完成，均来自注入 clock |
| 时区 | 时间必须带时区（aware） |
| 送模型上下文 | system（提示词 + 当前状态：步骤、可用工具、计数、待答题题干与四选项）+ 最近 10 条历史（5 轮）+ 当前学生句 |
| 状态块刷新 | 每次调模型前按当前 state 重建 system；同回合换步/改计数不滞后 |
| 状态块不含答案 | 只取 id/prompt/options；未知 pending 视为「无」 |
| 会话 ID | `uuid.uuid4().hex` |
| `start_session` 校验顺序 | 先课 `KeyError(lesson_id)`，再方式 `KeyError(mode_name)` |
| 会话不存在 | 统一 `KeyError(session_id)`，先于幂等查询 |
| `Engine.close` | 幂等；关闭后继续用属于未定义行为 |

### 3.5 可靠性、存储与并发

| 细节 | 裁决 |
|---|---|
| 幂等顺序 | 先拿会话锁，再查历史回复 |
| 重复 ID | 返回首次 `Reply`，不调模型、不记历史 |
| 失败回合 | 抛 `TurnFailed`，不提交，ID 不占用 |
| 提交原子性 | 状态、两条消息、幂等记录与 version 校验同一事务 |
| 唯一写库点 | `SessionStore.commit_turn` |
| 提交时校验 | `commit_turn(..., lock=handle)`；version 不符整轮不落库 |
| 锁丢失 | `refresh` 或提交校验失败抛 `LockLost`，Engine 转 `TurnFailed` |
| 锁粒度 | 按会话；不同会话互不等待 |
| 锁机制 | 租约锁行 + 短事务；version 单调递增 |
| 库与锁同一个类 | 锁行与提交共享事务边界；拆类会让「提交仍持锁」靠自觉 |
| 租约 | 默认 120 秒，可构造注入；过期判定用数据库时间 |
| 续租 | 每次调模型前 `refresh()`；成功不改变 version |
| 连接 | 无连接 facade：每次操作短开；句柄只持元数据 |
| 建议表 | `session_locks(session_id, owner, version, lease_until)`，`lease_until` 为服务端秒 |
| `:memory:` | 不支持，记入 NOTES 局限 |

### 3.6 CLI

| 细节 | 裁决 |
|---|---|
| 参数错误 | argparse 负责，退出码 2 |
| 运行时错误 | stderr + 退出码 1，不打印 traceback |
| 默认值 | 见 README「命令行」一节 |

## 4. 并发与失败时序

```
handle_message(sid, text, cmid)
  └─ 会话存在？否 → KeyError(sid)
  └─ with store.session_lock(sid) as lock:   # 跨进程租约，持 owner + version
       ├─ cmid 命中 get_reply → 直接返回旧 Reply
       ├─ 载入 state 与 history（锁内，顺序才有保证）
       ├─ _run_turn(..., lock)                # 纯内存；每次调模型前 lock.refresh()
       │     └─ _run_llm 抛异常 → TurnFailed（不提交）
       └─ commit_turn(..., lock=lock)         # 事务内校验 version
     LockLost → TurnFailed（不落库，ID 不占用）
```

## 5. 共享夹具

| 夹具 | 用途 |
|---|---|
| `repo_root` / `samples_dir` | 仓库根 / `samples/` |
| `clock` / `fixed_clock` | 固定在 2026-01-01T00:00:00Z |
| `step_clock` | 每次 `now()` 前进 1 秒 |
| `clock_factory` | 自定义时间序列的 `FixedClock` |
| `course` / `course_dict` / `lesson` | 示例课程、原始 dict、`cells` 课 |
| `course_mode` / `pretest_mode` / `modes` | 两种学习方式与映射 |
| `mode_dict_factory` | 合法配置基底 + 覆写（WP1） |
| `write_mode_file` | 把配置写进临时 JSON 文件 |
| `session_state_factory` | 造 `SessionState`（WP3） |
| `db_path` | `tmp_path / "db.sqlite"` |
| `make_llm` | `ScriptedLLM` 工厂 |
| `engine` / `make_engine` | 真 `Engine`，WP4 起可用 |

## 6. 非目标

以下设计层能力本期不实现，照抄会与 README 或隐藏测试冲突：空轮重试一次、`ask_policy` 三档、`done` 步固定引导、旁路子会话、`search_material`、`mode` 表与 copy-on-write、错题本、`Enrollment`、摄取管线、自定义方式预演、路径总数上限、DESIGN 的 12 张表、未列出的配置字段（忽略）。

## 7. 变更记录

| 日期 | 变更 | 人 |
|---|---|---|
| 2026-12-14 | 初版：冻结接口、夹具与口径 | WP0 |
| 2026-12-14 | 增补：version 进提交、租约用库时间、无连接 facade | WP0 |
| 2026-12-14 | 改名：`storage.Storage` → `session_store.SessionStore` | WP0 |
| 2026-12-14 | WP1 补三条口径：步骤缺 `tools`/`next` 键从严报错；`correct_count`/`wrong_count` 逐步骤清零、跨步累计的是 `asked`；计数阈值不与课程题目数比对（题目出完会重复出） | WP1 |
| 2026-12-14 | WP3：三工具实现完成，补出题轮转与空题库口径 | WP3 |
| 2026-12-15 | 工具回执：选项带 A–D 前缀、`ignored` 加 `reason`（含课程答案非法）；system prompt 须钉选项顺序（WP0 定，WP3 落） | WP3 |
| 2026-12-15 | 重复键不检测：JSON 里重名的步骤、重复的 `when` 条件键、重复的 `to` 都按「后者覆盖前者」折叠，`load_mode` 只看折叠后的结果。只对文件入口可用 `object_pairs_hook` 发现，会与 dict 入口不一致，故不做；手写配置时重复键等于静默改配置 | WP1 |
| 2026-12-15 | 改名：`SessionLock.fence` → `SessionLock.version`，`session_locks.fence` 列同步改为 `version`；语义不变（单调递增，提交时核对） | WP2 |
| 2026-12-15 | WP5 评审确认：`_replay` 改名 `_lookup_reply`（查询已有幂等回复，不执行回放）；`_run_turn` 的 `lock` 参数改为必填，生产路径不再有无锁分支 | WP5 |
| 2026-12-15 | 引擎 system 消息加入当前状态块（步骤、可用工具、计数、待答题题干与选项），每次调模型前刷新；`_build_messages(state, history, text)` 直接生成带状态的 system | lead |
| 2026-12-15 | 选项字母收敛为 `tools.CHOICE_LETTERS`，engine 状态块与课程答案校验不再自备常量 | lead |
| 2026-12-15 | 图检查只按「可能首条命中」的规则建边：同 `after_tool` 工具只留最早一条；同类计数条件只留「阈值最小者中最早」一条（计数每次 +1、命中即清零，更大阈值永远等不到）。死规则仍留在 `Step.next`，只是不进图；不模拟工具语义（如 `grade_answer` 依赖待答题、`after_tool: grade_answer` 遮蔽计数），记为已知局限 | lead |
