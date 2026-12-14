# AGENTS.md

写给在本仓库工作的 AI 编码代理（以及人类协作者）：项目是什么、什么不能碰、每类任务怎么做。
**优先级**：用户当轮的明确指令 > 本文件 > 仓库内其它文档。冲突时按优先级取舍，并在回复里说明。

> 体量约束：本文件上限 **24KB**，`docs/` 下每篇上限 **32KB**。改动后必须自检，见 §6。

## 0. 协作规范（0.1–0.3、0.5 为硬性，0.4 为提交信息约定）

### 0.1 文档尺寸预算（AGENTS.md 24KB / docs 32KB）

| 对象 | 上限 | 超限时怎么办 |
|---|---|---|
| `AGENTS.md` | 24,576 字节（24KB） | ①先压缩；②仍超则按主题拆到 `docs/`，本文件只留 3–5 行索引（§6） |
| `docs/**/*.md` 单篇 | 32,768 字节（32KB） | ①先压缩；②仍超则继续拆成 `docs/<主题>/<子主题>.md` |

- **压缩**指删重复表述、把长段落清单改成表格、把示例和代码块换成指向源码/测试的链接；不是删掉规范本身。
- 新增内容约 ≥3KB 时，默认直接写进 `docs/`，只在 §6 索引加一行，不要塞进本文件。
- 不要往这些文件里放：工具输出、日志、生成物、变更流水账、超过 20 行的代码块。
- 任何改动如果让文件超限，必须在**同一次改动**里解决，不能留给下次。

### 0.2 功能开发一律在新工作树上进行

本仓库会有多个会话同时开发，主检出必须保持干净、随时可交付。

- **必须建工作树**：任何功能开发或改动（改 `learnflow/`、`tests/`、`samples/` 的实质内容，或改设计/说明文档）都在**新建的 git worktree** 里做，不在主检出（`main` 分支所在的那个工作区）上直接改。
- **可以不建**：只读操作——读代码、跑测试、看日志、搜索、给方案、回答问题。

```powershell
# 在仓库根目录
git worktree list                                  # 先看清已有哪些工作树
git status --short                                 # 除 .agents/ 等工具状态外不应有改动
git worktree add .agents\worktrees\<task> -b <task>   # <task> 用 kebab-case，如 fix-idempotency
# 之后所有改动、测试、提交都在 .agents\worktrees\<task> 里完成
```

- **统一落点**：工作树一律建在 `.agents/worktrees/<分支名>`——手敲 `git worktree add`、IDE 自带的 worktree 功能、某些 agent 工具自动创建的工作树，都收敛到这个路径；工具默认建在别处，就改用 `git worktree add` 建到该路径。建好切到该目录再动手，**中途别退回主检出**：读和改都用工作树内的路径；一旦回到主检出，这一轮就视为结束，之后要改必须重新进入（或停下来问用户）。
- `.agents/` 是工作树与工具状态目录，**已在 `.gitignore` 中忽略**：主检出出现 `?? .agents/` **不算脏**，不要 `git add`，也不要删别人的工作树。
- 工作树里可能没有 `AGENTS.md`（它进版本库之后才有）：规则一律以主检出这份为准，进入工作树后照旧执行本文件。
- **动文件前的硬校验**：`git rev-parse --show-toplevel` 必须是 `<repo>\.agents\worktrees\<task>`。若输出指向主检出（本机是 `F:\project\learnflow`），说明你改动会直接落到 `main`——停手，先进工作树。
- 一个工作树只做一件事；分支名与任务名一致，前缀用 `feat/`、`fix/`、`test/`、`docs/`、`refactor/`。
- 不要切换、覆盖或 stash 别人的工作树与未提交改动；对别人的改动执行 `git checkout`、`git reset --hard`、`git clean` 视为破坏。
- 收尾报告：工作树路径、分支名、`git diff --stat`、测试结果；「是否合并回 `main`」由用户决定。
- **导入路径陷阱**：主检出的 `.venv` 是 editable 安装（`pip install -e`），指向主检出。在工作树里跑测试前先确认导入的是当前工作树的代码：

```powershell
<主检出>\.venv\Scripts\python.exe -c "import learnflow; print(learnflow.__file__)"
```

（本机主检出是 `F:\project\learnflow`。）输出必须落在**当前工作树**内；否则从工作树根目录执行（工作目录优先于 site-packages），或在该工作树内另建 `.venv`。

### 0.3 必须经用户批准才能 git commit

未经用户**明确**批准，不得执行：

- `git commit`、`git merge`、`git rebase`、`git push`、`git tag`、`git cherry-pick`；
- 创建/删除/重命名分支或移除工作树（`git branch -d`、`git worktree remove`）——建任务工作树按 §0.2 执行，其余需批准；
- 任何会丢改动的操作：`git reset --hard`、`git checkout -- <path>`、`git clean`、`git stash`。

- 批准只对**当次**提交内容有效；内容变了（多改一个文件、改提交信息）需要重新确认，上一次批准不延伸到下一次。
- 标准流程：`git status` + `git diff` 自检 → 报告「将提交的文件清单 + 一行摘要 + 已跑过的测试」→ 得到「可以 / 提交」这类明确答复 → 才执行 `git commit`。
- 不要用 `--no-verify` 绕过钩子；不要 `--amend` 已推送的提交。
- 无需批准（只读）：`git status`、`git diff`、`git log`、`git show`、`git blame`、`git worktree list`。
- 提交信息按 §0.4 写：`type(scope): 摘要` + 说清「为什么」的正文。

### 0.4 提交信息规范（Conventional Commits）

格式：`<type>(<scope>): <摘要>`，空一行后可选正文，末尾可选 footer。

| 部分 | 要求 |
|---|---|
| `type` | 必填，见下表；拿不准用 `chore` |
| `scope` | 可选，用模块名：`engine`、`modes`、`cli`、`tests`、`docs`、`repo`、`deps` |
| 摘要 | 中文祈使句，≤50 字，句末不加句号；写「做了什么」，不写「改了一些东西」 |
| 正文 | 空一行后写「为什么、放弃了什么、影响面」；一个提交只讲一件事 |
| footer | 破坏接口写 `BREAKING CHANGE: 说明`；关联任务写 `Refs: ...` |

| type | 用在 |
|---|---|
| `feat` | 新增行为、命令或配置能力 |
| `fix` | 修 bug，正文附复现方式或对应用例 |
| `refactor` | 不改变外部行为的结构调整 |
| `perf` | 性能、并发、减少模型调用 |
| `test` | 只改测试 |
| `docs` | 只改文档（README / DESIGN / NOTES / AGENTS / docs） |
| `chore` | 构建、依赖、忽略规则、仓库杂务 |
| `revert` | 回滚某次提交，正文写被回滚的 hash |

反例：`update`、`修改`、`fix bug`、`wip`、`temp`、`提交`——检索不到意图，等于没写。

```text
feat(engine): 同会话重复 client_msg_id 直接返回首次 Reply

幂等键存在库里而不是进程内存，所以 Engine 重建后仍能命中；
并发到达的两句由会话级锁串行，只有第一句调模型。
```

```text
fix(modes): 计数条件写成 true 时被当成合法整数

isinstance(True, int) 为真，配置校验放行了布尔值；改为显式排除 bool。

Refs: tests/test_modes.py::test_reject_bool_count
```

### 0.5 先方案、后开工（并行协作）

**任何开发任务开工前，先在 `plans/` 下写一份方案，用户确认后再开工作树动手。** 方案期间只读代码，不写实现。

方案至少包含：模块拆分、**文件属主**、依赖与并行顺序、每个模块的验收标准。

- `plans/` 已在 `.gitignore` 中，属本地工作文档，不进版本库；方案变更直接改该文件。
- **按文件切，不按功能切**：一个文件同时只有一个会话能改；热点文件（如 `engine.py`）由单一会话独占。
- **共享契约先定**：`tests/conftest.py`、`docs/decisions.md`（歧义裁决）由"地基"会话一次写定，其他会话只许追加。
- **完成即合并**：一个模块合一次；合并前先 rebase `main` 并跑全量 `pytest`，禁止攒到最后一起合。
- **验收独立**：由不参与开发的会话负责（读 diff + 跑全量 + 跑一遍 CLI），开发会话不自验。
- **并发度 ≤ 5**：独立文件有限，再多是在等锁而不是在开发。

## 1. 项目是什么

`learnflow` 是后端笔试题**题目二**的实现：一个**配置驱动**的学习方式引擎。

- 输入：一门课（`samples/cell_biology.json`）+ 一种学习方式配置（`samples/modes/*.json`）+ 学生的一句话；
- 引擎：模型只决定「调哪个工具、怎么说」；状态推进、工具白名单、判分、幂等由代码保证；
- 状态持久化到 `db_path`，要满足整轮回滚、同会话串行、跨会话并行。

题目一的完整设计在 `DESIGN.md`。**题面是 `README.md`，它是评测口径：与代码或注释冲突时以它为准。**

**当前状态**：脚手架已导入；`modes.load_mode`、`Engine`、`cli.main` 仍是 `NotImplementedError`，因此 `tests/` 现在会失败——这是预期状态，不是环境坏了。

## 2. 目录与职责

| 路径 | 状态 | 说明 |
|---|---|---|
| `learnflow/models.py` | 已提供，**不可改** | `Course/Lesson/Question/ToolCall/LLMResponse/Reply/SessionState/Message` 等数据类 |
| `learnflow/clock.py` | 已提供，**不可改** | `Clock` 协议 + `SystemClock`；历史时间戳必须来自注入的 clock |
| `learnflow/llm.py` | 已提供，**不可改** | `LLMClient` 协议、`TOOL_SPECS`、`ScriptedLLM`、`DemoLLM`、`QwenLLM`、消息格式说明 |
| `learnflow/modes.py` | 待实现 | `load_mode` 与配置校验（`ModeConfigError`） |
| `learnflow/engine.py` | 待实现 | `Engine`：会话、步骤、工具、存储、并发、`TurnFailed` |
| `learnflow/cli.py` | 待实现 | `python -m learnflow ...` 四个子命令与错误处理 |
| `samples/` | 已提供 | 课程与两种学习方式；测试和 CLI 都用它 |
| `tests/` | 自己的 | pytest；`test_example.py` 可替换或扩展 |
| `DESIGN.md` | 交付物 | 题目一，≤3 页 |
| `NOTES.md` | 交付物 | ≤1 页：关键决定、与设计的差异、局限、AI 使用 |
| `README.md` | 题面 | 评分口径，不要改 |
| `docs/` | 按需创建 | 本文件溢出内容的落点（§0.1） |

## 3. 硬约束

- **不要修改已提供文件的字段名、函数签名、类名、模块路径**（`models.py`、`clock.py`、`llm.py`，以及 `Engine.__init__`、`load_mode` 的签名）；评估方会用自己的测试调用这些接口。`Mode`/`Step`/`Rule` 的字段可以换成自己的类型。
- 包本身**只用标准库**（`pyproject.toml` 无运行时依赖）；测试依赖 `pytest`、`pytest-cov`。
- **单元测试不得调用真实模型**：用 `ScriptedLLM` / `DemoLLM`；`--llm qwen` 只要求能跑通，不参与评分。
- 题目明确不做：登录鉴权、加密、前端、部署、监控。做多不加分，篇幅明显超出会扣分。
- 环境：Windows + PowerShell；评测口径是 CPython 3.11。仓库根目录的 `.venv` 就绪后（本机是 3.11.9），所有命令一律用它；新环境按下面三步建：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

- 系统 PATH 上的 `python` 可能是 3.15（scoop），与评测环境不一致：不要用它跑测试，也不要去覆盖或卸载它。

常用命令（在仓库根目录或工作树根目录执行）：

```powershell
.\.venv\Scripts\python.exe -m pytest                          # 全量
.\.venv\Scripts\python.exe -m pytest tests\test_x.py -q -k 名字 # 单个
.\.venv\Scripts\python.exe -m learnflow start s1 cells course
.\.venv\Scripts\python.exe -m learnflow --db tmp.db say <SESSION_ID> "开始"
```

## 4. 行为要点（动手前先读 `README.md` 对应章节）

| 主题 | 要点 |
|---|---|
| 工具 | 只有 `explain` / `ask_question` / `grade_answer`；传给模型的 `tools` 只放**当前步骤**白名单内的条目，按配置顺序 |
| 步骤推进 | 每个工具执行后按当前步骤 `next` **顺序**检查，第一条命中的规则生效；进入新步骤时答对/答错计数清零、待答题清空 |
| 越权调用 | 判据是「处理该调用时所在的步骤」（同一次返回里，前面的调用可能已换步骤）；被拒的记入 `Reply.rejected_tools`，不执行，但仍要回一条 `role="tool"` 消息 |
| 轮数 | `max_tool_rounds` 默认 4，`<1` 抛 `ValueError`；到上限时最后一次返回里的工具照常执行，之后不再调模型 |
| 判分 | 由代码判：`choice` 为 A–D，不区分大小写、忽略首尾空白；无待答题或参数非法时无效果 |
| 出题 | `ask_question` 按课程顺序出本会话未出过的题，出完从头再来；替换未答的待答题；结果含题干和四个选项，**不含答案** |
| 幂等 | 同会话内重复 `client_msg_id`：直接返回首次 `Reply`，不调模型、不重复记历史；并发到达也只处理一次；失败那次不占用 ID，可重试 |
| 失败回滚 | 模型抛异常 → 抛 `TurnFailed`；这一句的状态与历史全部不保存，已执行工具的副作用也撤销 |
| 并发 | 同一会话串行（后到者等待，两句话都处理，历史里每句后紧跟自己的回复）；不同会话互不阻塞；状态不要放进程内存 |
| 持久化 | 用同一 `db_path` 新建 `Engine` 能接着用，包括 `client_msg_id` 记录（SQLite 或 JSON 均可，`*.db` 已 gitignore） |
| 历史 | 学生消息时间取开始处理时、回复时间取处理完成时，均来自注入的 `clock`；送给模型的 `messages` 至少含最近 5 轮 |
| CLI | 错误写 stderr + 非零退出码，**不打印 traceback**；默认 `--db learnflow.db --course samples/cell_biology.json --modes samples/modes --llm demo` |

更细的契约（每条非法配置、示例对话）在 `README.md` 与 `DESIGN.md`，不要在这里复述。

## 5. 工作方式

- **先读再改**：动 `modes.py` 先读完 README「学习方式配置」一节；动 `engine.py` 先读「引擎」一节与 `llm.py` 的消息格式说明。
- **测试优先**：每个行为先写会失败的用例再写实现；修 bug 必须先有用例复现。测试要能发现真实 bug，不为覆盖率凑数。
- **小步迭代**：一次改一处 → 跑相关测试 → 再继续。跨多处改动用一次 `apply_patch` 落完，别留半成品。
- **不猜**：给结论前跑命令。说「测试通过」必须附实际输出；没跑就明说没跑。
- **不越界**：不顺手重排无关代码、不升级依赖、不引入第三方库、不改 `.gitignore`（除非任务就是它）。
- **并发友好**：开工前看 `git worktree list` 与 `git log --oneline -5`，确认没人在同一分支同一目录改同一处；提交前先对比 `main` 是否有新提交，必要时在自己的分支上 rebase（rebase 也需批准，见 §0.3）。
- **语言**：文档、提交信息、面向用户的回答用中文；标识符与命令用英文。
- **交付报告**：改了什么、为什么、测试证据、未验证到的风险、是否建议合并。

## 6. 尺寸自检与文档索引

改动本文件或 `docs/` 后执行（PowerShell）：

```powershell
Get-Item AGENTS.md | ForEach-Object { "{0}: {1} B / 24576 B" -f $_.Name, $_.Length }
Get-ChildItem docs -Recurse -Filter *.md -ErrorAction SilentlyContinue |
  ForEach-Object { "{0}: {1} B / 32768 B" -f $_.FullName, $_.Length }
```

任一数值超过上限，就地压缩或拆分，不要带着超标内容提交。

`docs/` 索引（拆分后在此登记）：

| 文档 | 内容 |
|---|---|
| 暂无 | 本文件尚未超限，未拆分 |

## 7. 提交前检查清单

- [ ] 开发任务开工前，`plans/` 下有经用户确认的方案（§0.5）
- [ ] `git rev-parse --show-toplevel` 指向 `.agents/worktrees/<task>`（不是主检出），主检出没有多余改动（`?? .agents/` 这类工具状态不算）
- [ ] `pytest` 全绿（或明确说明哪些是预期失败）
- [ ] 没改已提供文件的签名/字段，没引入非标准库依赖
- [ ] 测试不依赖真实模型、网络或真实时钟
- [ ] `AGENTS.md` 与 `docs/**` 都在尺寸预算内
- [ ] 没有把 `.venv/`、`*.db`、`.coverage`、`__pycache__/` 带进提交
- [ ] 提交内容已获用户明确批准（§0.3），提交信息符合 §0.4（type/scope/摘要/正文为什么）
