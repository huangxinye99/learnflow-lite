# 提交与合并细则

> 结论在 `AGENTS.md` §0.3 / §0.4；本文件是执行细节。改规则时两处同步：一处结论、一处细节。

## 0. 暂存：暂存区是人工验收区

进了 index 的改动等于「人看过、准备提交」，所以默认不碰 `git add`：

- 改完留在工作区（未暂存），随时可改可弃。
- 只有用户明确说「提交」之后才暂存，并且**一次性暂存本次全部改动**，不留「一半暂存、一半工作区」的混合状态。
- 暂存范围只含当前任务：`git add <file>` 精确添加；同一文件混有其它任务的改动时，先 `git diff` 核对全部 hunk，再 `git add -p` 逐块暂存。
- 不夹带无关改动：格式化重排、顺手改的注释、还没定稿的 `DESIGN.md` 之类。
- **方案批准只授权改代码，不授权任何 git 操作**；方案里不得把 `commit` / `merge` / `push` 写成可执行步骤。

## 1. 格式

```
<type>(<scope>): <摘要>

- 做了什么 + 为什么
- 行为变化：改了什么、影响谁
```

## 2. type

| type | 用在 |
|---|---|
| `feat` | 新增行为、命令、配置能力 |
| `fix` | 修 bug，正文附复现方式或对应用例 |
| `refactor` | 不改变外部行为的结构调整 |
| `style` | 纯格式、空白、排版 |
| `perf` | 性能、并发、减少模型调用 |
| `docs` | 只改文档（README / DESIGN / NOTES / AGENTS / docs） |
| `chore` | 构建、依赖、忽略规则、仓库杂务 |
| `build` | 打包与构建配置（`pyproject.toml` 的 build 段等） |
| `test` | 只改测试 |
| `revert` | 回滚某次提交，正文写 hash 与原因 |

## 3. scope

`engine`、`modes`、`session_store`、`tools`、`cli`、`tests`、`docs`、`repo`、`deps`。

- 前五项对应 `learnflow/` 下可改的模块文件：`engine.py`、`modes.py`、`session_store.py`、`tools.py`、`cli.py`；`models.py`、`clock.py`、`llm.py` 不可改，不设 scope；`samples/` 归 `repo`。
- **只写一个**，不写 `(engine,modes)` 这种并列。
- 必须是本次改动真正触及的模块；横跨多个模块时选改动主体，或直接省略。
- 不要用功能名代替模块名（`idempotency`、`rollback` 都不是目录）。

## 4. 摘要（subject）

- 中文，动词开头：添加、修复、重构、优化、移除、合并、新增
- ≤72 字符，末尾不加句号
- 不用「已」「了」等完成态助词（写「修复重复提交」而不是「修复了重复提交」）
- 一个提交只讲一件事；想做两件事就拆两个提交

## 5. 正文（body）

- 空一行与摘要分隔；中文；用 `- ` 无序号列表逐条写，不写散文段落
- 每条写「做了什么 + 为什么」，不要只复述代码逻辑
- **可以省略**：单模块、变更点 ≤2、摘要已说清
- **必须写**（满足任一）：跨 ≥2 模块 / 改动文件 ≥3 / 增删行数 ≥40 / 含行为变化（函数签名、错误码、CLI 输出、默认值、步骤推进规则）/ 新增或删除配置项
- **必须自包含**：读者只看提交记录就能理解，禁「方案 C」「按上轮讨论」这类只有对话上下文才懂的代号
- **只写最终保留的东西**：试过又推翻的方案、写完又删的字段不写，读者会去源码里找一个不存在的东西
- **落笔前核实对象名**：正文里的类名、函数名、文件名、配置键，先 `grep` 一次确认存在
- **行为变化必须点名**：签名、CLI 参数、错误信息、默认值、状态推进规则，逐条写清
- **顺带改动要么点名、要么拆出去**：格式化、注释、无关文档修改都算
- 末尾 footer：破坏接口写 `BREAKING CHANGE: 说明`，关联任务写 `Refs: tests/test_x.py::test_y`

## 6. 合前门禁

合并回 `main` 之前，在**工作树内**依次跑，全过才算过门禁：

```powershell
git rebase main                                        # 先同步最新主线
.\.venv\Scripts\python.exe -m pytest                   # 必须全绿
.\.venv\Scripts\python.exe -m learnflow start s1 cells course   # CLI 冒烟
```

- 合并后在 `main` 上**再跑一次** `pytest`：merge 可能引入「两边各自干净、合起来不干净」。
- 任一失败就回工作树修，不要直接在 `main` 上改。
- 缺项（比如 `--llm qwen` 没有 key）必须在报告里写明缺什么。

## 7. 合并后清理（顺序固定，最后一条核对）

1. `git worktree remove --force .agents/worktrees/<task>`，再用 `Test-Path` 确认目录消失；报错就手工删干净。
2. **不要用 `git worktree prune` 收尾**：它只清 `.git/worktrees/` 里的注册，目录和残骸还在磁盘上——`git worktree list` 看着干净了，东西没清掉。
3. `git branch -d <task>`：fast-forward 后用 `-d` 就够；报「未合并」说明确实有东西没进 `main`，回去查，不要用 `-D` 盖过去。
4. 删除 `plans/` 里对应的方案文件（不进版本库，只能手工删）；未完成或搁置的方案留下。
5. **核对**：`git worktree list` 只剩 `main`；`.agents/worktrees/` 下没有空壳目录；`plans/` 里没有已完成方案。

`.agents/` 与 `plans/` 都在 `.gitignore` 里，残骸对 `git status`、`git diff` 全不可见，只能靠第 5 条核对。

## 8. 反例

- ❌ 无类型前缀：`配置 pytest`
- ❌ 无正文却说不出为什么：`fix(engine): 修一个问题`
- ❌ 对话代号：`删除栈式切换（方案 B）`
- ❌ 记录已舍弃的中间形态：`新增 pending_tool 字段`（最终没进代码）
- ❌ 引用不存在的对象名：`移除 is_work_entry 判别`
- ❌ 把设想写成已发生的修复：`修正重复提交返回旧 Reply`（该行为从未存在，应写「新增」）
