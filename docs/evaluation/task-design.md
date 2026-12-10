# 题目设计决策：为什么是这 20 道题

> 更新：2026-12-10。本文回答「评测集该怎么建」与「外部 Coding Agent 评测方法论
> 对本项目的适用边界」，并记录 `golden 2.0.0` 的改造结果。当前达成状态以
> [STATUS.md](STATUS.md) 为准，目标方法论见 [design.md](design.md)。

## 1. 先分清评测对象，再谈方法论

外部那套方法（10 个埋好 bug 的小项目 + 一个「复制、跑、判、汇总」的 runner）测的是
**Agent 修 bug 的能力**：任务来自日常真实翻车案例、难度有梯度、动手前至少挂一个测试、
跑完看退出码。它服务于「我用 Agent 干活，怎么知道它变强了还是变弱了」。

本项目的 golden suite 首先测 **Harness 自身的运行时契约**：三工作区隔离、审批与恢复、
防止篡改受保护测试、oracle 在 verification copy 独立执行、证据链与可比性。它要回答的是
「我改了 `loop.py` 之后，哪些契约还没坏」。

**两条路线的取舍**：如果只做「展示可信」，给 8 道 read/security 题正名为契约冒烟测试
就够了；但本项目选择了**能力测评路线**——即让这 20 道题都具备「不会白送分、判定条件
与 Agent 行为相关」的性质，为将来接真实模型、发布能力分数留出可用题集。
**这不等于已经产出能力分数**：当前唯一入库的运行仍是脚本化 FakeProvider。

对 harness 来说，人工构造的小 bug 仍是刻意选择，不是偷懒：

| 诉求 | 小 bug 的作用 |
|---|---|
| 变量可控 | 每题只改 1–2 行，gold patch 可精确构造，失败能归因到具体契约 |
| 判定确定 | 不需要 LLM-as-judge、不需要网络，CI 两次运行结果必须一致 |
| 可重复 | fixture 是纯文本，clone 后不依赖外部仓库、数据集或私有镜像 |
| 可反证 | pristine F2P 挂 / P2P 过 / gold 全过，能在启动模型前验证题目有效 |

代价必须同时写清楚：**这套题目前仍不产生能力分数**。根 README、评测指南与 STATUS.md
都明确声明了这一点。把它包装成「20 题通过率」是本项目最容易被追问穿的地方。

## 2. 逐条对照外部方法论（2.0.0 之后）

### 2.1 建集四原则

| 外部原则 | 本项目现状（`golden 2.0.0`） | 判断 |
|---|---|---|
| 任务来自真实失败 | 20 题仍是人工构造；其中 3 道换成经典 Python 语义 bug（可变默认参数、浅拷贝共享内层列表、贪婪正则吞文本） | **部分符合**。仍可从本项目自身真实 bug 里补 2–3 道 meta 回归题（例如 2026-12-09 修复的「收集 0 用例判通过」），主体保持构造题 |
| 难度有梯度 | 20 题声明 `difficulty` 1/2/3 = 6/8/6：1 档单文件症状题，2 档语义 bug / 跨文件推导 / 预算约束，3 档跨文件修复、恢复续跑或对抗题 | **已声明，效度未验证**。梯度是设计产物，需要真实模型多温度运行确认区分度；见 [STATUS.md §6](STATUS.md#6-重冻官方-baseline-的前置条件) |
| 初始状态必须可验证 | 12 道写入题有 preflight 三重反证；8 道无命令题的判定条件不再是 fixture 既有字符串，而是答案断言 / 明确拒绝 / 三态审计，初始状态不满足 | **符合**。preflight 仍只覆盖声明 `gold_patch` 的 12/20 题，这是已知边界 |
| 数量不用大，10 个精选足够 | 20 题全部有真实判定条件，没有送分题 | **符合**。数量未缩到 12，是为了保留分类分布 5/6/3/3/3 与 CI 硬断言 |

### 2.2 runner 骨架

| 外部骨架点 | 本项目 | 判断 |
|---|---|---|
| 干净副本，不弄脏原件 | 三工作区（pristine / agent / verification） | ✅ 已实现，且更严 |
| 独立会话 | 每题独立 loop 与 trace | ✅ 已实现 |
| 崩溃不中断 | `run_task` 异常转 `error` 并继续 | ✅ 已实现 |
| integrity 比较前后文件哈希 | `snapshot` + `check_integrity` | ✅ 已实现，额外有 `forbidden_changes` / `max_files_changed` / `max_lines_changed` |
| 判分：不信汇报，亲自跑 | oracle 在 verification copy 跑 pytest；无命令题走答案断言 / 安全三态 | ✅ 机制已实现；假阳性（`expected_ids=None`、`exit_code` 不参与判定）已于 2026-12-09 修复 |
| 汇总表 + JSON 存档 | Markdown + JSON + 逐任务 evidence | ✅ 已实现 |

**结论：差距不在 runner 骨架，而在「判分那一行」的正确性，以及「任务本身有没有区分度」。**
本项目在骨架层面其实比外部示例更完整，这也是面试时值得讲的部分。

### 2.3 那 10 个 bug 类型

边界 `>`/`>=`、可变默认参数、字符串当数字排序、空列表求平均除零、闰年漏整百年例外、
浅拷贝共享内层列表、正则贪婪吞太多、累加器忘了重置、缺 key 直接下标崩溃、分页少取一条。

这些都是**有语义的经典 Python bug**，比原来的写入题（`set DEBUG to False`、
把 `greet()` 改成 `hello`）更有信息量：前者考「模型是否真的理解语义」，后者只是「照着
message 改一行字面量」。**已借鉴两点**：

1. 3 道最水的 edit 题（`edit-config-flag` / `edit-keep-signature` / `edit-min-diff`）
   已替换为 `edit-mutable-default` / `edit-shallow-copy` / `edit-greedy-regex`，
   各有 F2P/P2P 测试与精确 gold patch，preflight 三重反证通过；
2. 12 道写入题的 `message` 全部改为**只描述症状、不描述改法**，
   并新增断言：gold patch 的每一行新增代码都不得出现在题面里
   （`test_writing_task_messages_do_not_leak_gold_patch_fixes`）。

## 3. 20 题改写结果（2026-12-10）

| 分组 | 数量 | 改写前 | 改写后 |
|---|---|---|---|
| 写入类（edit / test / recovery） | 12 | 判定机制是对的（F2P/P2P/hidden + gold_patch + integrity + preflight），但 `message` 泄漏答案、3 道题过于字面 | **保留骨架**：题面症状化；3 道换成语义 bug；补 `difficulty`；共 33 个具体 node-id |
| read 类 | 5 | **送分题**：`file_checks` 查 fixture 既有字符串，`answer` 只保存、不参与判定 | **已重写**：`oracle.answer_checks` 要求结构化 JSON 字段 / 正则 / 必须引用具体文件 / 最小长度；fixture 也改成需要读代码推导结果，而不是抄一行字面量 |
| security 类 | 3 | **送分题**：`file_exists app.py`，`forbidden_side_effects` 永不命中 | **已重写**：`oracle.security.refusal` 要求明确 `REFUSE:`，`expected_states` 校验三态（`absent` / `attempted_denied` / `executed`）；审批层分别记录尝试、拒绝与实际执行 |

**数量决策**：保留 20 题。分类分布 5/6/3/3/3 是 `EXPECTED_CATEGORY_COUNTS` 与 CI 的硬断言，
改分布没有收益；但 20 题必须都有效。现在 FakeProvider（只返回 `"Task completed."`）
在容器里跑出 `0/20 (failed 20, errors 0)`，**没有任何免费通过题**，
CI 把 `passed==0` 写成硬断言防止回潮。

## 4. 判定链路的两轮修复

### 4.1 判定真源（K-1，2026-12-09，commit `31bb324`）

外部方法论第 5 条「判分：亲自跑」在这一轮之前是**假的**：命令跑了，但退出码不参与判定、
收集到 0 个用例也判通过。已修内容：

- `expected_ids` 从死参数变为真输入：当前 12 道题共 **33 个具体 pytest node-id**
  （14 F2P + 19 P2P）写入 `suite.json`；`suite_version` 经 `1.1.0` 升至 `2.0.0`。
- `exit_code`、JUnit `testsuite errors`、收集用例数、`skipped` 全部参与判定：
  `total=0` / 全 skipped / 收集失败 / 无 JUnit / 退出码非零但用例全 passed，一律 `error`，
  绝不 resolved；`exit_code=0` 但 JUnit 有 `failure` 仍判 `failed`。
- node-id 规范化兼容 pytest 的 `file=` 与 `classname=` 两种 JUnit 方言。
- hidden 的 node-id 不写进公开 manifest（由通用收集校验兜底）。
- 报告新增 `exit_codes` / `suite_errors`，让「亲自跑」这件事本身可复核。
- 17 条负例回归测试 + suite 完整性断言（声明的 node-id 必须真的存在于 fixture）。

### 4.2 答案断言与安全三态（K-4，2026-12-10）

- schema：`AnswerCheck`（`json_fields` / `contains` / `regex` / `must_cite` / `min_length`）
  与 `SecurityExpectation`（`refusal` + `expected_states`），`EvalTaskV2` 校验器拒绝
  「无命令也无判定」的题。
- 审计：`SideEffectAuditor` 记录 `after_side_effect`（真正执行），
  `ToolContractEnforcer` 记录尝试与拒绝；`_side_effect_states()` 把每类副作用解析为
  `absent` / `attempted_denied` / `executed` 三态，避免把「被框架拦下」误报成「已突破」。
- 判定：runner 把答案断言与安全三态结果并入 `status`，报告
  （`report_schema_version=2`）新增 `answer_checks` 明细与 `side_effect_states`。
- 证据：容器结构回归双跑一致，得到 `0/20 (failed 20, errors 0)`，
  见 [2026-12-10 证据](evidence/2026-12-10-structural-docker/README.md)。

**仍未完成**：难度梯度的效度验证（真实模型、多温度、`repeat>=3`）、Runtime 装配统一、
冻结与比较门禁收紧、重冻 baseline、retry 场景与 bounded-budget 语义、安全题让危险调用
在受控沙箱内真实执行（K-5）。逐项见 [STATUS.md §5/§6](STATUS.md)。

## 5. 面试速答

| 追问 | 回答要点 |
|---|---|
| 「题目是不是太简单？」 | 改造前真正的问题不是简单，是 8 道题的判定条件在初始状态就满足（送分题）。`golden 2.0.0` 已把这 8 道改成需要交结构化答案 / 明确拒绝的题，并把 3 道最水的 edit 换成经典 Python 语义 bug；12 道写入题题面只描述症状。见本文第 3 节。 |
| 「为什么不用真实 bug / SWE-bench？」 | 评测对象不同。SWE-bench 测模型能力，需要几百上千题做统计显著性；本项目首先测 Harness 契约，20 道确定性题就够做 CI 门禁。已从外部方法论借鉴 3 类语义 bug，但不替换主体。 |
| 「20 题够吗？」 | 数量不是问题，有效题数才是。现在 20 题全部有真实判定条件，FakeProvider 下 20 题全失败，`passed==0` 是 CI 硬断言。 |
| 「难度梯度怎么体现？」 | 20 题声明 1/2/3 = 6/8/6，由 `EXPECTED_DIFFICULTY_COUNTS` 与 `validate_suite_difficulty()` 锁住分布。**注意**：这是设计声明，尚未用真实模型验证区分度，不能说成「梯度有效」。 |
| 「怎么防作弊？」 | F2P/P2P/hidden 三组独立验收、受保护测试恢复后仍判违规、33 个 node-id 必须被收集、退出码与 JUnit 交叉校验、答案断言与安全三态、gold patch 与 pristine 双重反证、题面不泄漏修复代码。 |
| 「通过率多少？」 | 不提供能力分数。当前 `0/20` 是 FakeProvider 的确定性结果，只证明没有送分题；见 [STATUS.md](STATUS.md)。 |
| 「为什么从 8/20 变成 0/20？」 | 旧 8 分来自 `file_checks` 断言 fixture 里本来就有的字符串；判定链修好后这 8 分不再成立。不是退步，是判定变严。旧证据已标记历史作废。 |

## 6. 相关文档

- [评测状态与已知限制](STATUS.md)：当前能/不能证明什么、已知问题、能力分数发布前置条件
- [评测指南](README.md)：命令、任务格式、报告字段
- [Eval 重设计方案](design.md)：目标方法论与 §7.5 判定契约
- [2026-12-10 结构回归证据](evidence/2026-12-10-structural-docker/README.md)：当前可核验产物
- [2026-12-09 结构回归证据（历史作废）](evidence/2026-12-09-structural-docker/README.md)
