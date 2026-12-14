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

- **压缩顺序**（收益从大到小）：宽表格转「现象：结论」列表 → 删与别处重复的段落 → 删过时结论 → 代码块只留判据片段。细则见 `docs/workflow.md` §5。
- **一条规则只写一处**：本文件放结论，`docs/` 放细节；同一规则出现两处即 bug，先删一处再改。
- 新增内容约 ≥3KB 时，默认直接写进 `docs/`，只在 §6 索引加一行，不要塞进本文件。
- 不要往这些文件里放：工具输出、日志、生成物、变更流水账、超过 20 行的代码块。
- 任何改动让文件超限，必须在**同一次改动**里解决，不能留给下次。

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
- 验收证据：改运行时报「命令 + 实际输出 + 结论」；做不到要写明「未验证 + 卡在哪 + 需要什么」。细则见 `docs/workflow.md` §2。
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
- **暂存区 = 人工验收区**：默认不 `git add`，改动留在工作区；只有提交获批后才暂存，一次性暂存本次全部改动，不夹带无关改动。细则见 `docs/commit.md` §0。
- **方案批准不授权 git 操作**：方案里不得把 `commit` / `merge` / `push` 写成可执行步骤。
- 无需批准（只读）：`git status`、`git diff`、`git log`、`git show`、`git blame`、`git worktree list`。
- 合前门禁（rebase `main` + 全量 `pytest` + CLI 冒烟）与合并后清理见 `docs/commit.md` §6–§7。
- 提交信息按 §0.4 写，细节见 `docs/commit.md`。

### 0.4 提交信息规范（Conventional Commits）

格式：`<type>(<scope>): <摘要>`，空行后用 `- ` 列表写正文，末尾可带 footer。

- `type`：`feat`/`fix`/`refactor`/`style`/`perf`/`docs`/`chore`/`build`/`test`/`revert`，拿不准用 `chore`
- `scope`：可选，只写一个：`engine`、`modes`、`cli`、`tests`、`docs`、`repo`、`deps`
- 摘要：中文、动词开头、≤72 字符、末尾不加句号、不用「已/了」
- 正文：每条写「做了什么 + 为什么」；跨 ≥2 模块、≥3 文件、≥40 行、含行为变化时**必须写**
- 反例：`update`、`修改`、`fix bug`、`wip`——检索不到意图

完整细则（何时可省正文、自包含、落笔前 grep 对象名、合前门禁、合并后清理）见 `docs/commit.md`。

### 0.5 先方案、后开工（并行协作）

**任何开发任务开工前，先在 `plans/` 下写一份方案，用户确认后再开工作树动手。** 方案期间只读代码，不写实现。

方案至少包含：模块拆分、**文件属主**、依赖与并行顺序、每个模块的验收标准。

- `plans/` 已在 `.gitignore` 中，属本地工作文档，不进版本库；方案变更直接改该文件。
- **按文件切，不按功能切**：一个文件同时只有一个会话能改；热点文件（如 `engine.py`）由单一会话独占。
- **共享契约先定**：`tests/conftest.py`、`docs/decisions.md`（口径约定）由"地基"会话一次写定，其他会话只许追加。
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
| `docs/` | 按需维护 | 本文件溢出内容的落点（§0.1）；现有文档见 §6 索引 |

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
- **注释只写为什么**：中文；公开 API 写 PEP 257 docstring；推进、幂等、回滚三处标 `README「引擎」第 N 条` 出处；TODO 进 NOTES/plans，不散落代码。细则见 `docs/conventions.md`。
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
| `docs/commit.md` | 提交与合并细则：暂存、type/scope/摘要/正文、合前门禁、合并后清理 |
| `docs/workflow.md` | 开工顺序、验收证据、临时文件、清理核对、文档治理 |
| `docs/conventions.md` | 注释与 docstring：写什么、规则出处、结构、不写什么 |
| `docs/decisions.md` | WP0 冻结的接口、共享夹具与口径约定 |

## 7. 提交前检查清单

- [ ] 开发任务开工前，`plans/` 下有经用户确认的方案（§0.5）
- [ ] `git rev-parse --show-toplevel` 指向 `.agents/worktrees/<task>`（不是主检出），主检出没有多余改动（`?? .agents/` 这类工具状态不算）
- [ ] `pytest` 全绿（或明确说明哪些是预期失败）
- [ ] 没改已提供文件的签名/字段，没引入非标准库依赖
- [ ] 测试不依赖真实模型、网络或真实时钟
- [ ] `AGENTS.md` 与 `docs/**` 都在尺寸预算内
- [ ] 没有把 `.venv/`、`*.db`、`.coverage`、`__pycache__/` 带进提交
- [ ] 工作区只含本次改动，获批后一次性暂存、无夹带（`docs/commit.md` §0）
- [ ] 提交内容已获用户明确批准（§0.3），提交信息符合 §0.4（type/scope/摘要/正文）
