# LearnFlow 学习方式引擎 · 设计文档

> **状态**：设计稿，待评审 · **对应实现**：`learnflow/`（Lite：3 个工具、单节课、SQLite）· 差异与局限见 `NOTES.md`
> **结论**：学习方式是一份可校验的状态机配置——模型只决定「调哪个工具、怎么说」，不碰状态、不碰答案。

## 1. 摘要

同一份材料要支持自由提问、按课程推进、学生自定义三种用法，并能随时切换而不互相破坏。做法是把「学习方式」抽成声明式状态机（步骤、可用工具、材料范围、推进规则），引擎执行、模型只做调用决策与措辞；状态全部外置，因此多端并发、多进程部署、失败重试都不依赖进程内存。

## 2. 背景与范围

**目标**：一份材料三种用法且切换不破坏；新增方式不改代码；多端并发下进度不丢、同一句不重复处理；20–300 页材料上传后 1 分钟可学第一课。\
**非目标**：登录鉴权、加密、前端、部署、监控。

| 约束 | 数值 | 设计含义 |
|---|---|---|
| 注册 / 峰值在线 | 1 万 / 2,000 | 引擎必须无状态才能水平扩 |
| 时延 / 限流 | 3–10 秒 / 300 rpm | 在途上限约 30 个调用，供不应求 |
| 材料规模 | 20–300 页 | 正文不能进 prompt |
| 首课就绪 | ≤ 60 秒 | 拆课异步、首课优先 |

按人均每 2 分钟一条估算，2,000 在线需要 17–67 次/秒调用，是配额的 3–13 倍。所以 **2,000 在线 ≠ 2,000 并发推理**：必须排队、分级（实时对话 > 后台出题）；超载时实时消息提示"高峰期稍候"，后台出题暂停，已有会话只读可看。

## 3. 总体架构

```text
App/Web ──HTTPS──▶ API 网关
  │
  ├─▶ 学习引擎（无状态）──complete──▶ 调度器 + 模型 API（300 rpm）
  │        └─ 存：会话库 session/turn ｜ 内容库 ｜ 错题本
  │
  └─▶ 摄取 worker（拆课 / 出题）
           └─ 存：对象存储 原文 ｜ 任务表 job ｜ 内容库（写入）
```

**同步路径**：网关 → 引擎 → 调度器 → 模型，一回合内完成。\
**异步路径**：上传只登记材料与任务，解析、拆课、出题由 worker 后台推进。

## 4. 领域模型

### 4.1 学习方式

| 组成 | 表达 | 谁定义 / 谁执行 |
|---|---|---|
| 步骤 | `steps{name → {tools, next}}`，`next` 空即终点 | 代码 |
| 可用工具 | `tools[]` | 代码定义；模型只能从中挑 |
| 材料范围 | `materials.scope`：`all` / `course` / `lesson` | 代码定范围；模型决定检索什么 |
| 推进条件 | `next[{when, to}]`，工具执行后检查，首个命中生效 | **只由代码判定** |
| 提问通道 | `ask_policy`：`on` / `side` / `off` | 代码；模型只决定取不取知识 |

`materials.scope` 三档只是检索集合大小：`lesson` 只当前课（默认，不串课）、`course` 整门课、`all` 该生全部材料。步骤声明的能力随 `state` / `Reply` 下发，前端据此渲染成选项卡片或问答框——"页面跟着配置变"的机制在后端。

### 4.2 控制权边界

**模型提议，代码裁决。** 左列必须确定，右列允许出错重试（两列是职责分类，不是逐行对照）：

| 代码必须做 | 模型可以做 |
|---|---|
| 推进、计数清零、`asked` 轮转 | 判断在不在教学话题上 |
| 工具与 `choice` 参数校验 | 调哪个工具、几轮 |
| 判分（答案不出服务端） | 措辞、追问 |
| 幂等、锁、配额 | 推荐方式（只选，不生成） |

**空轮与坏参数**：模型返回既无文本也无工具调用时视为无效轮，重试一次（计入 `max_tool_rounds`），仍空则 `TurnFailed`；参数 JSON 解析失败退化成空参数，交给校验拒绝。

### 4.3 材料、提问与上下文

**材料不进 prompt，进工具回执。** `explain` 回本课正文，`search_material(query)` 回 top-k 切片与页码。`chunk` 是约 500 字的检索单位（带 `page_no` 与向量），`lesson.content` 是若干页重组后的教学单位，用 `chunk_from/chunk_to` 溯源——两者同源、颗粒度不同。

**每个步骤只声明一种通道**：讲解步负责讲，作答步负责答与判；没有知识工具（`explain` / `search_material`）就取不到正文，这是配置意图而非缺陷。提问按 `ask_policy` 三档：`on` 有知识工具就地答、没有则转旁路；`side` 一律转旁路；`off` 拒绝并引导——`done` 默认 `off`，任何输入都回固定引导，要继续就开新会话。检索只覆盖已就绪切片；零命中回"材料还在处理中或暂不可用"（`failed` 不会自动变好），不让模型凭空作答。

**每轮上下文**：system（角色、约束、当前步骤、可用工具）+ 状态（`step`、计数、`pending` 题干与四选项）+ 检索切片 + 最近 5 轮纯文本 + 本轮工具回执；**绝不含** `answer`、他人数据、整本正文。5 轮是规范下限，设计取 5–10 轮加超窗摘要、Lite 只做 5 轮；题干与选项要给、答案不给——模型不判分，但要复述题目、组织讲评。历史投影只含文本轮、工具回执只在当轮，所以没有"半个工具配对"。

### 4.4 会话模型

```
Course        lessons[] + 材料引用；owner_id 为 NULL 是平台预置课，否则是上传者的私有课
Enrollment    (student_id, course_id) 唯一：选课状态、开始/完成时间
  Session     enrollment_id + lesson_id + mode_id：step、correct/wrong、pending、asked
    Turn      session_id + client_msg_id：状态快照、Reply
```

`Course` 与 `Enrollment`（选课记录）**不是上下层**：前者是内容、全体共享一份；后者是某个学生参与这门课的那一行。

- **会话粒度是「一节课 × 一种方式」**，`mode` 创建时固定；换课＝新建会话。同一节课可并存多个会话（换方式、重学、另一台设备重开）互不干扰；跨会话汇总只落在 `Enrollment`（进度）与 `wrongbook`（错题）。多端用的是**同一个 `session_id`**，不是两个会话。
- **课程进度不单独存**："下一课"＝按 `lesson.seq` 第一个"没有 done 会话"的课；"继续上次"由客户端记住 `session_id`。两者都能从会话派生，而单调游标在跳课、重学、多会话并存时都会算错——所以 `Enrollment` 只回答"这个学生在学这门课"，不回答"学到哪"。
- **一份材料生成一门私有课**（`owner_id` 为上传者），他人不可见；重复上传按 `(student_id, sha256)` 幂等。

### 4.5 多方式共存

课程学到一半问了个无关问题，做法不是"切模式"，而是"开分支"：

- **旁路子会话**：`parent_session_id` 指回原会话，方式是内建的 `free`（工具即 `explain` + `search_material`），材料范围 `all`；原会话一行状态都不改——进度在库里，不在上下文里。**回来**时直接对原 `session_id` 说话，从原 `step`、原 `pending` 继续。
- **旁路不负责进度**：同一 parent 可有多条、可归档，自身不再派生（`free` 自带知识工具）。
- **不是万能后门**：先测步骤声明 `ask_policy: off`，否则学生一点就能把讲解调出来，"测"就白测了。

`free` 本身就是一份配置（内建、不可编辑）：起点即终点，永远停在问答步，不推进、不计数。

```json
{"name": "free", "start": "ask", "materials": {"scope": "all"},
 "steps": {"ask": {"tools": ["explain", "search_material"], "next": []}}}
```

### 4.6 扩展与演进

**新增一种方式＝加一个 JSON 文件**，创建与加载时校验，错误统一抛 `ModeConfigError`。三类：**结构**（文件读不到/JSON 坏、`name` 非空、`start` 是字符串、`steps` 非空对象、`tools` 与 `next` 类型正确）、**引用**（起点与目标存在、工具在可用集合内且不重复、`when` 恰好一个已知条件、`after_tool` 在本步 `tools` 里、计数是正整数且该步有 `grade_answer`——判分靠代码、题目恒为四选一，没有判分工具就产生不了计数）、**全局**（起点可达每一步、每步都能到终点）。

**自定义再加两道闸**：预演（`ScriptedLLM` 跑讲解、答对、答错三条脚本，50 步内走不到终点即拒）；规模（限**路径总数** ≤ 200，步数只留软阈值——步数少也能靠分支爆掉）。**校验放在边界**：创建时全量、加载时复查、执行时只查内存里的可用工具。

**修改是 copy-on-write**：每次保存插入新 `mode` 行（同名 `rev` 递增），旧行归档；会话钉 `mode_id`，老会话按旧版跑完，新会话用新版。**不做迁移**——把进行中的会话接到新版，要判"`step` 还在不在、`pending` 的题还在不在、计数是否还有意义"，等于要求配置有形式化语义，判不准，判错则改写一份已推进过的状态。**"立刻生效"靠重开满足**：保存后提示"本节课仍按原方式，下一节起用新版"，并给"按新方式重学本节课"按钮——实现就是新建一个同课同方式的会话。

**AI 推荐＝选一个 + 填参数，不生成配置**：依据错题本与进度打分（错误集中在少数知识点 → 先测后讲；概念题成片答对 → 只做题；数据不足 → 讲解优先），作为新建会话时的预选并附一句理由，学生可改，不介入已有会话。

## 5. 数据模型

列级定义（逻辑模型，不绑定方言；ID 与时间为字符串，计数为整数，JSON 存文本列，向量为独立列）：

```sql
course(id PK, title, material_id FK NULL, owner_id NULL, created_at)
  -- material_id 指回生成它的材料（平台预置课为 NULL）；owner 为 NULL 即平台预置课
lesson(id PK, course_id FK, seq, title, content, chunk_from, chunk_to)  UNIQUE(course_id, seq)
  -- seq 是 JSON 数组下标的持久化形式（库里行没有顺序）；chunk_* 只在摄取链路有值，Lite 恒为 NULL
question(id PK, lesson_id FK, seq, prompt, options_json, answer)
  UNIQUE(lesson_id, seq)                                        -- 同上；四选一，answer 只在服务端
material(id PK, student_id, sha256, pages, status, created_at)  UNIQUE(student_id, sha256)
chunk(id PK, material_id FK, seq, page_no, text, vec)           -- 检索单位
enrollment(id PK, student_id, course_id FK, status, created_at, finished_at)
  UNIQUE(student_id, course_id)      -- status: active 在学 / archived 退课；完成时间看 finished_at
session(id PK, enrollment_id FK, lesson_id FK, mode_id FK, step, correct_count, wrong_count,
        pending_question_id, asked_json, done, parent_session_id, created_at, updated_at)
turn(id PK, session_id FK, client_msg_id, state_snapshot_json, reply_json, created_at)
  UNIQUE(session_id, client_msg_id)                             -- 幂等键；快照取回合结束状态
message(id PK, session_id FK, turn_id FK, seq, role, text, at)  -- history()
session_locks(session_id PK, owner, fence, lease_until)       -- 会话租约锁；fence 即 fencing token（Lite 名为 version）
answer(id PK, session_id FK, question_id FK, choice, correct, at)  -- 只追加，错题本由它物化
wrongbook(student_id, course_id FK, question_id FK, wrong_count, last_outcome, last_at)
  PK(student_id, course_id, question_id)  -- 按课程聚合；是否订正＝last_outcome，不再单独存列
mode(id PK, name, rev, owner_id NULL, config_json, status, created_at)
  -- 同名 rev 递增；删除只归档，老会话仍能加载
job(id PK, material_id FK, stage, scope_id, status, checkpoint_json, attempts, next_retry_at,
    lease_owner, lease_until, fence, created_at)
  UNIQUE(material_id, stage, scope_id)  -- quiz 的 scope_id = lesson_id；lease/fence 管 worker 互斥与旧写入拒绝
```

四张表带 `status`，取值各有边界：`material.status` 走 §7 的管线状态机；`job.status ∈ pending / running / ok / failed / dead`（死信）；`enrollment.status ∈ active / archived`；`mode.status ∈ active / archived`（`archived` 仍可加载，供老会话回放）。

## 6. 并发与一致性

1. **同会话串行、跨会话并行**：锁粒度 `session_id`，后到者等待、两句都处理；**模型调用期间不持有写事务**，否则一次 3–10 秒的调用会卡住全库。粒度必须是会话——全局锁会让一个会话等模型时压住所有人。
2. **回合原子**：状态在内存副本上推演，成功才一次事务提交；模型失败整轮丢弃，已执行工具的副作用随之撤销。
3. **进程内不放状态**：计数、`pending`、去重表、配额令牌全在共享存储；锁带 `fencing token`，滚动发布不丢。
4. **配额先于并发**：全局限流器 + 优先级队列，实时对话优先于后台出题。
5. **错题本是视图不是状态**：`answer` 只追加，`wrongbook` 按 `(student, course, question)` 物化、可重算，与状态同事务提交；它**不参与状态机**（不出题、不推进、不改计数），否则同一学生两个会话会互相影响；计数随步清零，它则跨步骤、跨会话累计。

## 7. 异步管线：拆课与出题

每个阶段落一行 `job`，记录 `status`、`checkpoint`、`attempts`、`next_retry_at`——进程崩了任务还在，这就是续跑的凭据。

```
uploaded → parsing → outlining → lesson_ready(第 1 课) → generating_rest → ready | degraded | failed
```

| 阶段 | 用什么 | 成本 |
|---|---|---|
| 解析（无文本层走 OCR）+ 拆课 | 不用模型 | 秒级 |
| 结构识别：目录 + 每章首段定边界 | 1 次模型调用 | 3–10 秒 |
| 出题：每课一行 `job`，按课并行 | 每课 1 次 | 3–10 秒/课 |

- **1 分钟可学第一课**：首课只跑解析/结构/拆课 + 首课出题（2–3 次调用），其余后台续跑；300 页整本约 30–60 课，按 300 rpm 只能排队。
- **部分成功也可续**：每课一行独立 `status`，重试单元就是那一行、从自己的 checkpoint 继续；`material` 的汇总状态由子任务推导（全完成 `ready`、有失败 `degraded`）；材料按 `sha256` 唯一，重复提交返回同一 `material_id`，不出两遍题。
- **出题结果与 job 完成同事务**：模型调用在事务外；生成题目的全部 `question` 写入与 `UPDATE job SET status='ok', checkpoint_json=..., lease_owner=NULL WHERE id=? AND status='running' AND lease_owner=? AND fence=?` 在同一事务提交。条件更新 rowcount≠1（锁已被接管）或任一步失败就回滚：提交前崩溃，题和状态都不存在，重试会重新调模型但不会留下第二套题；提交后 job 已是 `ok`，不再生成。`question UNIQUE(lesson_id, seq)` 只是防重数据约束，不能替代这条边界。
- **worker 租约 + fencing token**：领取是单条条件更新（`status='pending'`，或 `status='running'` 且 `lease_until < now()`），同时 `fence = fence + 1`、写入 `lease_owner/lease_until`；只有拿到 fence 的 worker 才能调模型，调用前/中按 `id + lease_owner + fence` 续租，rowcount=0 立即放弃。租约过期被接管后，旧 worker 的提交按 `fence` 条件改不到行而回滚，只保留一个生效结果。口径是**恰好一份生效结果**，不是恰好一次生成：模型无幂等键，崩溃或接管可能重调并得到不同题组，败者结果丢弃；要减少重调可把原始结果先写进 `checkpoint_json`（同样按 fence 条件写），但崩溃窗口仍存在。

## 8. 验证策略

| 层 | 手段 | 抓什么 |
|---|---|---|
| 配置 / 引擎 | 校验器单测 + `ScriptedLLM` 回放 | 配错即拒；推进、拒绝、清零、上限、终态 |
| 属性 | 随机配置 × 随机调用序列 | 必达终点、计数非负、重放一致 |
| 模型 | 意图标注集 + 工具合法率 | 换 prompt / 模型后的退化 |
| 线上 | 灰度、拒绝率 / 轮数 / 失败率 | 上线影响面可控 |

**改完一个方式怎么算"没变坏"**：把固定脚本（讲解、答对、答错、越权调用）在旧版与新版配置上各重放一遍，对比 `step` 序列、终态、计数与被拒工具——两版是不同的 `mode_id`，对比有确定对象；不一致处必须能解释。这条也是"修改"的验收标准。

## 9. 决策记录

| 决策 | 放弃了什么 | 为什么 |
|---|---|---|
| 方式＝声明式状态机 | 每种方式写一个类 | 类数量随人数增长，无法枚举 |
| 推进与计数由代码判定 | 交给模型判断 | 模型推动的状态无法回放、断言 |
| 判分由代码 | 由模型判分 | 答案不该离开服务端 |
| 材料进工具回执 | 正文常驻 prompt | 300 页撑爆预算 |
| 题外话开旁路会话 | 会话内栈式切模式 | 两套规则共用一份计数，会串 |
| 状态与进度外置 | 进程内存 + sticky | 换设备、重启即丢 |
| 校验两处 + 预演 | 只在创建时静态校验 | 写入路径不止一条；能加载≠能走完 |
| 修改＝归档旧版 + 建新版 | 版本号 + 回合切新版 + 迁移闸 | 迁移要判语义兼容，判不准 |
| 错题本按课程物化 | 按会话独立 / 当作状态 | 跨会话才有意义，删除会抹史 |

## 10. 已知限制

设计层确定的两条：意图路由依赖输入层显式信号，纯文本下由模型判断、不保证确定；检索质量决定问答质量，召回与 rerank 未展开。Lite 的裁剪与全部局限见 `NOTES.md`。

## 附录 A 示例学习方式：先测后讲

```json
{
  "name": "pretest", "start": "pretest",
  "steps": {
    "pretest":  {"tools": ["ask_question", "grade_answer"],
                 "next": [{"when": {"wrong_count": 1}, "to": "explain"}, {"when": {"correct_count": 2}, "to": "done"}]},
    "explain":  {"tools": ["explain"], "next": [{"when": {"after_tool": "explain"}, "to": "practice"}]},
    "practice": {"tools": ["ask_question", "grade_answer"], "next": [{"when": {"correct_count": 2}, "to": "done"}]},
    "done":     {"tools": [], "next": []}
  }
}
```

先测两题，**答错 1 题即转讲解**，直接答对 2 题则提前结束——"先测后讲"和"讲解→练习→复习"的全部差别只在这份配置。它与 `samples/modes/pretest.json` 逐字一致，Lite 能直接加载；设计层只多一个 `materials.scope`（Lite 按"未列出的字段忽略"跳过）。

## 附录 B 端到端示例：学到一半问题外话，再回来

场景：`course` 方式学到 `practice`，已答对 1 题，`pending` 是 `cells-q2`；记课程会话为 `sid-1`、旁路为 `sid-2`。作答（A–D 或选项卡片）优先于提问，其余按本步 `ask_policy` 判定。

| # | 事件 | 状态变化 |
|---|---|---|
| 1 | 问「线粒体为什么像细菌？」 | `sid-1` 不变；新建 `sid-2`（`parent=sid-1`、`free`、材料 `all`），由它调 `search_material` |
| 2 | 「回到课上」 | 回 `sid-1`，复述第 2 题，步骤不推进 |
| 3 | 「C」→ `grade_answer` | `correct=2` → `step=review`，清零并清空 `pending` |
| 4 | 「为什么是 C？」 | 转 `sid-2` 取本课正文答；`sid-1` 仍 `review` |

第 4 行是通道划分的结果：**作答留在课程会话，提问离开课程会话**。`practice` / `review` 不给 `explain` 是故意的——想听讲解就回 `explain` 步，或去旁路问。
