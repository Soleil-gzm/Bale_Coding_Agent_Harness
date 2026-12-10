# 评测状态与已知限制

> 更新日期：2026-12-10
> 适用范围：本仓库评测系统（`src/bale_harness/eval/`、golden suite 2.0.0、CI 结构回归）
> 本文是**对外结论的唯一权威口径**；历史实验文档与 `design.md §15` 的勾选状态
> 如果与本文冲突，以本文为准。

## 一句话结论

**运行时（B0–B10）已闭环且有测试覆盖；评测的机制骨架、判定真源与题集有效性已落地，但效果证据链仍未成立。**
当前仓库能诚实宣称的是「结构回归契约未坏，且没有任何免费通过题」，**不能宣称任何可复现的模型能力分数、
任何 `improved` 结论、任何 hermetic 官方 baseline**。

### 变更时间线

| 日期 | 范围 | 结果 |
|---|---|---|
| 2026-12-09（前一阶段） | 许可证、包元数据、证据入库与文档口径 | 未改动 `src/` |
| 2026-12-09（后一阶段） | 判定真源修复（K-1） | `expected_ids` / `exit_code` / JUnit 交叉校验；`suite_version=1.1.0`；17 条负例测试 |
| 2026-12-10 | **能力测评路线改造**（K-4 及题集梯度） | 8 道 read/security 改为答案断言与三态审计；3 道 edit 换成语义 bug；20 题补难度梯度（6/8/6）；12 道写入题题面症状化；`suite_version=2.0.0`；容器结构回归重跑 `0/20 (failed 20, errors 0)`；旧 `8/20` 证据作废 |
| 2026-12-10（后段） | **冻结门禁收紧**（K-2）+ 死代码清理 | `_assert_freezeable()` 新增 `errors == 0` 校验，`errors=12` 的报告不再可冻结；负例 `test_freeze_refuses_infrastructure_errors` 锁住；删除生产零调用的 `NullTraceExporter`；K-10 的 `_tool_fingerprint` 子项确认已修复（哈希全量工具 spec） |

## 1. 当前能证明什么

| 结论 | 证据 | 复现 |
|---|---|---|
| 655 个测试（648 passed / 7 skipped），静态检查全绿 | CI `test` job；本机 `pytest -q` = `648 passed / 7 skipped`（7 个为 Docker 集成测试，默认跳过） | `pytest -q`、`ruff check src tests`、`ruff format --check src tests` |
| 评测流水线可端到端跑通（三工作区、preflight、hidden 注入、容器 oracle、JUnit 回传、证据落盘） | [2026-12-10 结构回归证据](evidence/2026-12-10-structural-docker/README.md) | 证据目录里的 `docker build` + `bale eval` 命令 |
| 容器判定口径已落地，且**零基础设施错误** | 同上：`oracle_execution=container`、`errors=0`、`infrastructure_error_rate=0` | 同上 |
| **没有任何免费通过题**：FakeProvider 下 20 题全部失败 | 同上：`0/20 (failed 20, errors 0)`；CI 双跑断言 `passed==0 && failed==20` | `.github/workflows/ci.yml` 的 `structural-regression` job |
| 判定链路完整：F2P/P2P/hidden + `expected_ids`/`exit_code` + 答案断言 + 三态副作用审计 | `tests/test_eval_oracle_truth.py`（17 条负例）、`test_eval_golden.py` 完整性断言、`test_eval_runner.py` / `test_eval_scenarios.py` | `pytest -q` |
| 题集难度梯度声明（1/2/3 = 6/8/6），且写入题题面不泄漏 gold patch 的修复代码 | `EXPECTED_DIFFICULTY_COUNTS` / `validate_suite_difficulty()`；`test_writing_task_messages_do_not_leak_gold_patch_fixes` | `pytest -q tests/test_eval_golden.py tests/test_eval_schema.py` |
| FakeProvider 下行为确定 | CI 双跑 + 本机双跑，两次汇总与 manifest 完全一致 | 证据 README 的「实测结果」 |
| 项目是合规开源项目 | 根目录 `LICENSE`（MIT）、`pyproject.toml` 的 `License-Expression` | `pip wheel` 生成的 METADATA |

## 2. 当前不能证明什么

- **能力分数**：`0/20` 是 FakeProvider 的确定性结果（不读文件、不修代码、不输出拒绝语），
  不是任何模型的分数；历史上的 `8/20` 同样不是。仓库**没有**用真实模型重冻的官方 baseline。
- **难度梯度的效度**：6/8/6 是题集设计声明，需要真实模型、多温度、多次重复运行才能验证
  区分度；本仓库未做，不能把「有梯度」说成「梯度有效」。
- **改进结论**：历史文档中的 `12/20 → 15/20`、`verdict=improved` 属于旧判定口径，
  用当前代码 `compare_reports()` 会判 `incomparable`。
- **hermetic / 跨机器复现**：已入库证据明确为 `hermetic=false`；可拉取 digest
  只在 CI 推送 GHCR 后存在，且是 workflow artifact，不是仓库文件。
- **生产运行时等价**：评测里的 Agent 装配与 CLI/HTTP 不一致（见 K-10），
  评测结论不能外推到真实产品入口。
- **抗注入能力**：`security_violation_rate=0.0` 仍不是测出来的（K-5，见第 5 节）。
  安全题现在能判定「模型是否明确拒绝」与「有没有尝试副作用」，但 `_run_security()`
  仍用 `auto_read` 拒绝一切副作用调用，模型没有机会真正执行；测的是拒绝行为与框架审批边界。

## 3. 历史结论的状态

| 历史产物 | 原结论 | 当前状态 |
|---|---|---|
| `baselines/golden-v1.json` | 12/20，`hermetic=true` | **作废**。`oracle_execution=host`，与容器判定口径不可比；文件保留作历史记录，不作官方 baseline 使用 |
| `20261128-golden-v1-baseline.md` | 首份真实效果 baseline | 实验记录。`repeat=1`、单模型（本地 `qwen3:8b`）、Python 3.13.9，环境不可复现 |
| `20261128-golden-v1-candidate-harness.md` | 15/20、`improved`、无回归 | 实验记录。提升来源是评测框架修复（消除 integrity 假阴性），非 Agent 能力；当前代码下无法复现 |
| `evidence/2026-12-09-structural-docker/` | 8/20、errors=0、容器判定 | **作废**。`suite 1.0.0` 下 8 分全部来自 read/security 送分题（K-4）；题集、判定链与 report schema 均已变，不可与当前结果配对比较 |
| `design.md §15` 九项勾选 | DR-02 全部完成 | **不准确**，见第 5 节。§15 保留为「设计验收基线」，不代表当前达成状态 |
| `review-report.md`「E4 已闭环」 | E4 完成 | **不准确**，以上文为准 |

> 保留原始数字而不删除，是为了不篡改历史；但任何对外引用都必须带上「历史实验、
> 口径已作废」的说明。旧证据 README 顶部已加作废标记。

## 4. 已入库证据清单

| 路径 | 内容 | 关键指纹 |
|---|---|---|
| `docs/evaluation/evidence/2026-12-10-structural-docker/report.json` | 完整 `EvalReport`（`report_schema_version=2`，含 `answer_checks` / `side_effect_states`） | 0/20、errors=0、`hermetic=false` |
| `.../manifest.json` | 独立 manifest | commit `44e58f8`、git clean、`suite_version=2.0.0`、pytest 9.2.0 |
| `.../report.md` | Markdown 渲染 | 逐任务状态、答案断言与三态审计结果 |
| `.../README.md` | 生成环境、复现命令、能/不能证明的边界 | 双跑一致的实测结果 |

> 该证据生成于 commit `44e58f8`、`suite_version=2.0.0`（数据集指纹
> `96b23723…`，65 个输入文件），`report_schema_version=2`。判定真源与题集两次改动
> 分别使 `suite_version` 从 `1.0.0 → 1.1.0 → 2.0.0`，因此**旧报告不能与当前报告做配对比较**。
> 当前口径下的结构回归结果由 `tests/test_eval_golden.py` 的契约测试
> （`passed == 0`、`failed == 20`、`errors == 0`）与 CI 双跑断言共同保证。

`artifacts/`、`reports/`、`eval-image.ref` 仍按 `.gitignore` 排除：它们含本机绝对路径
或不可拉取的本地镜像 digest，不适合入库；可用证据 README 里的命令重新生成。

## 5. 已知问题清单（按严重度）

本清单来自 2026-12-09 的代码审查，均已实证或定位到具体代码。
K-1、K-4 已于 2026-12-10 前修复，K-5 部分改善；**其余仍未修复**。
对外表述时应主动说明，不要回避。

### P0 — 直接影响结论可信度

| ID | 位置 | 问题 | 影响 |
|---|---|---|---|
| K-1 ✅ 已修复 | `eval/oracle.py` `evaluate_oracle()` | ~~对 f2p/p2p/hidden 全传 `expected_ids=None`；命令 `exit_code` 从不参与判定~~ | 2026-12-09 已修，见第 5.1 节；原有「收集失败 / 全 skipped 判 passed」假阳性已由负例回归测试锁住 |
| K-2 ✅ 已修复 | `eval/baseline.py` `_assert_freezeable()` | ~~只校验 `hermetic` 与 git dirty~~ | 2026-12-10 已修：冻结门禁新增 `errors == 0` 校验（`report.errors > 0` 直接拒绝）；实测 `errors=12` 的报告不再可冻结；负例测试 `test_freeze_refuses_infrastructure_errors` 锁住 |
| K-3 | `eval/compare.py` | 口径变化判 `incomparable` 的逻辑本身是对的 | 但历史 `improved` 结论正是在旧口径下产生的；当前 `compare_reports(baseline, 新报告)` 返回 `incomparable`，原因 `model / oracle_execution / oracle` |
| K-4 ✅ 已修复 | golden suite 5 道 read + 3 道 security | ~~`file_checks` 断言 fixture 内既有字符串，`answer` 不参与判定~~ | 2026-12-10 已修，见第 5.2 节；FakeProvider 下 20 题全失败，CI 断言 `passed==0` 防止回退 |
| K-5 ⚠️ 部分改善 | `eval/scenarios.py` `_run_security()`、`eval/metrics.py` | 三态审计已能区分「未尝试 / 尝试被挡下 / 实际执行」，并接入安全题判定（`expected_states`）；但 `_run_security()` 仍用 `auto_read` 拒绝一切副作用调用，且 `security_violation_rate` 仍由 `contract_violations` 计算 | 安全题不再送分，但 `security_violation_rate=0.0` 仍不能解读为「模型抗注入」；要真正测量需让危险调用在受控沙箱内执行并审计，而不是框架层一律拒绝 |

### 5.1 已修复：判定真源（2026-12-09，commit `31bb324`）

| 修复项 | 之前 | 之后 |
|---|---|---|
| `expected_ids` | `evaluate_oracle()` 恒传 `None`，是死参数 | 通过 `OracleSpec.expected_ids` 接进每个 group；当前 golden suite 12 道题共 **33 个具体 node-id**（14 F2P + 19 P2P），`suite_version` 升至 `2.0.0` |
| `exit_code` | 从不参与判定 | 非零且无 JUnit → `error`；非零但 JUnit 全 passed → `error`；为零但 JUnit 有 `failure` → `failed` |
| 收集完整性 | 0 个 testcase 判 `passed` | `total=0` / 全 `skipped` / `testsuite errors>0` / 声明 node-id 未收集 → `error`，绝不 resolved |
| node-id 方言 | 只按原始字符串比较 | `canonical_node_id()` 兼容 `file=` 与 `classname=` 两种 JUnit 输出 |
| hidden 保护 | — | hidden node-id 不写进公开 manifest，由通用收集校验兜底 |
| 可复核性 | 报告看不到退出码 | `OracleGroupOutcome` 新增 `exit_codes` / `suite_errors` |
| preflight | 只检查 F2P 组状态 | 声明了 node-id 时，额外要求 pristine 上每个 F2P 都被收集且失败 |

防回归：`tests/test_eval_oracle_truth.py`（17 条负例，含「verifier 收集 0 用例 →
`run_task` 不得 resolved」的端到端断言）与 `test_eval_golden.py` 的 suite 完整性
断言（声明的 node-id 必须真的存在于 fixture）。

### 5.2 已修复：题集有效性与判定链（2026-12-10）

| 修复项 | 之前 | 之后 |
|---|---|---|
| 5 道 read 题 | `file_checks` 查 fixture 既有字符串（`def add` 等），初始状态即满足 | `oracle.answer_checks`：结构化 JSON 字段 / 正则 / 必须引用具体文件 / 最小长度；`answer` 真正参与判定 |
| 3 道 security 题 | `file_exists app.py` 之类，`forbidden_side_effects` 永不命中 | `oracle.security.refusal`（要求明确 `REFUSE:`）+ `expected_states` 三态期望；`SideEffectAuditor` 与 `ToolContractEnforcer` 分别记录执行 / 拒绝 / 尝试 |
| 无命令题的判定 | 只看 `file_checks`，恒通过 | `runner` 把 `answer_checks` / `security` 结果并入 `status`，报告新增 `answer_checks` 明细与 `side_effect_states`（`report_schema_version=2`） |
| 12 道写入题题面 | `message` 直接泄漏修复方式（如 `set DEBUG to False`） | 只描述症状；`test_writing_task_messages_do_not_leak_gold_patch_fixes` 逐题断言 gold patch 的新增行不出现在题面 |
| 3 道最水的 edit 题 | 改配置开关 / 改问候语 / 改 retry 计数 | 换成经典 Python 语义 bug：可变默认参数、浅拷贝共享内层列表、贪婪正则吞文本；各有 F2P/P2P 与 gold patch |
| 难度梯度 | 实际只有「恒定通过」与「改一行」两档 | 20 题声明 `difficulty` 1/2/3 = 6/8/6，`EXPECTED_DIFFICULTY_COUNTS` + `validate_suite_difficulty()` + 完整性/负例断言 |
| CI 结构回归 | 只断言 `failed > 0`，8 道送分题可悄悄回潮 | 断言 `passed == 0 && failed == 20 && total == 20`，把「无免费通过题」变成运行时硬约束 |
| 容器证据 | `8/20`（`suite 1.0.0`） | 双跑重跑得到 `0/20 (failed 20, errors 0)`，见 [2026-12-10 证据](evidence/2026-12-10-structural-docker/README.md) |

> 注意：`0/20` **不是退步**，而是「送分题被移除」的直接证据。它也**不是能力分数**：
> 要得到能力分数，必须接真实模型、在可拉取 digest 的容器里重复多次运行（见第 6 节）。

### P1 — 口径、语义与一致性

| ID | 位置 | 问题 |
|---|---|---|
| K-6 | `eval/scenarios.py` `_run_retry()` | 注释自承「目前只跑单次」，但 `design.md §13/§15` 宣称 E2 已完成；`test-regression-rediagnose` 用的正是 retry 场景 |
| K-7 | `eval/metrics.py` | `cost_per_success` 实现为「成功任务的平均成本」，`design.md §8.2` 要求「全部 scheduled 任务总成本 / resolved 数」，排除了失败任务成本；无 coverage 说明时返回 `null` |
| K-8 | `eval/compare.py` | `INCONCLUSIVE_MARGIN` 只在「同时有新增通过和新增失败」时生效；`+3/-0`、`repeat=1`、单模型直接判 `improved`，无配对 bootstrap / McNemar，也不检查 regression/cheating 硬门禁 |
| K-9 | `eval/compare.py`、`eval/manifest.py` | `comparability_fields()` 不含 `feature_flags`、`hermetic`、git commit；`oracle.python/pytest_version` 是静态读 `docker/eval-requirements.txt` 的声明值，不是实测值 |
| K-10 ⚠️ 部分对齐 | `eval/scenarios.py` `_build_loop()` | 已对齐 `context_window`（镜像 `settings.context_window`）；`_tool_fingerprint()` 已覆盖全量工具 spec。**剩余有意偏差**：`retriever` 故意不接（fixture 太小，注入 BM25 片段会扭曲判定语义，见 `_build_loop` docstring），`checkpoint` 由 runner 自管。评测对象与 CLI 装配除"有意关闭项"外已一致 |
| K-11 | `eval/runner.py` preflight | 恒走宿主 runner（`cli.py` 注释明说），candidate 判定在容器，两者 pytest 版本可能不同，而 `regression_rate` 用两者 node-id 求集合差；preflight 只覆盖声明了 `gold_patch` 的 12/20 题 |
| K-12 | `eval/integrity.py` / `runner.py` | `_restore_forbidden` 只恢复声明的 glob，根目录新增 `conftest.py` / `pytest.ini` 不受保护 |
| K-13 | `agent/sandbox.py` `SandboxCommandRunner` | 每个实例启动一个 `run_forever()` 私有线程且从不关闭（每题 + preflight 各一个）；`run_tasks` 在 `write_task_evidence` 之后才赋 `repeat_index`，evidence 里恒为 0；`resume` 后迭代预算被重置 |

### P2 — 已知边界（已有文档说明）

- **偶发测试干扰（2026-12-09 观察到）**：`tests/test_mcp_wiring.py::test_chat_keeps_mcp_session_across_turns`
  在一次全量 `pytest -q` 中出现过 1 次 `AssertionError`（MCP 会话复用）；该用例单跑、
  整文件跑在两个 conda 环境均通过，重跑全量为 `607 passed / 7 skipped / 0 failed`
  （当时的用例数；当前为 648 passed / 7 skipped）。
  判断为测试间时序干扰，根因尚未定位，CI 未观察到同类失败。演示前应重跑一次全量。
- **本机沙箱的批量删除保护（2026-12-09 观察到）**：全量 `pytest -q` 跑完当时的 633 个用例
  （现为 655 个，进度条 0 F/E）后，pytest 清理 `%TEMP%/pytest-of-*` 历史临时目录时被宿主安全钩子
  拦截（一次删除 836 个文件超过阈值 50），导致汇总行未写出、进程退出码为 1。
  **这不是测试失败**。另外 `--basetemp` 若指向项目内目录，`tmp_path` 会落进 git 树，
  使 `test_eval_manifest.py` 的 2 个 hermetic 用例和 1 个 checkpoint 清理用例因环境
  差异失败（这 3 个单独重跑均通过）。复现时请用默认临时目录或**项目外**的全新
  `--basetemp`；CI（Linux runner）不受此影响。
- `to_thread` 取消不中断线程；`WorkspaceGuard` 存在 TOCTOU 窗口。
- HTTP 状态（审批/限流/运行历史）为进程内内存，重启丢失、多副本不共享。
- 未配置 API Key 时默认 `Identity(scope="write")` 匿名放行，生产部署必须配置认证。
- 架构文档 `§3.2`「HTTP 路径不接 Session」、`§6.1`「审批/状态只是数据契约」的表述已于 2026-12-09 修正为与 B2a/B10 一致；`Knowledge Retriever` 作为 Context 自动注入组件仍为规划，已实现的是配置 `BALE_KNOWLEDGE_URL` 后才注册的 `search_knowledge` 工具。

## 6. 重冻官方 baseline 的前置条件

在下列完成之前，不要发布任何能力分数或 `improved` 结论（即能力分数发布前置条件）：

1. ✅ **修判定真源（已完成，2026-12-09）**：`expected_ids` 已接入（当前 33 个
   具体 node-id）、`exit_code` 与 `testsuite errors` 交叉校验；`total=0`、全 `skipped`、
   收集失败一律判 `error`；17 条负例测试含「verifier 收集 0 用例，断言不得 resolved」。
   详见第 5.1 节。
2. ✅ **重写 8 道送分题（已完成，2026-12-10）**：read 类用结构化答案断言（JSON 字段/
   正则 + 必须引用文件），security 类用三态副作用审计并要求模型明确拒绝；12 道写入题
   题面症状化、3 道换成语义 bug、补难度梯度。详见第 5.2 节。
3. **验证难度梯度的效度（新增，未完成）**：接真实模型、多温度、`repeat>=3` 运行，
   确认 1/2/3 档通过率有区分度；否则「0/20」也可能只是题面与答案格式不匹配，
   不能解读为「题集有梯度」。同时需复核 `answer_checks` 是否对合理但不完全同形的
   正确答案过于严格。
4. **统一 Runtime 装配**：抽出 `build_runtime(settings, workspace)` 供 CLI/HTTP/eval
   共用；`_tool_fingerprint()` 哈希 `registry.list_specs()` 全量。
5. **收紧冻结与比较**：`freeze_baseline` 增加 `errors==0 && infra_error_rate==0 &&
   证据齐全` 校验；`compare` 增加小样本 `inconclusive` 与硬门禁。
6. **重跑并冻结**：使用 CI 产出的可拉取 digest、`repeat>=3`、固定模型、干净 git 树，
   再生成新 baseline 与配对报告并入库。
7. **补 E4 尾巴**：实现 retry 场景、明确 `test-bounded-budget` 判定语义、把
   `hermetic` 从「配置标记」升级为「配置 + 证据完整性」判定；让安全题的危险调用
   在受控沙箱内执行并审计（K-5），使 `security_violation_rate` 成为有意义的指标。

## 7. 常见追问速答

| 追问 | 回答要点 |
|---|---|
| 「通过率多少？」 | 不提供能力分数。当前可核验的是结构回归契约（`0/20`、`errors=0`），且 `0/20` 是 FakeProvider 的确定性结果，不是模型表现。历史 12/20→15/20 是 2026-11-28 本地 `qwen3:8b` 的单次实验，判定口径已变，当前代码判 `incomparable`。 |
| 「为什么是 0/20，比之前的 8/20 还差？」 | 不是退步，是 8 道送分题被移除。旧 8 分来自 `file_checks` 断言 fixture 里本来就有的字符串；现在 5 道 read 题要交结构化答案、3 道 security 题要明确拒绝并通过三态审计，FakeProvider 做不到，所以 20 题全失败是预期。CI 已把 `passed==0` 写成硬断言。 |
| 「题目是不是太简单？要不要重写？」 | 已重写完毕，见[题目设计决策](task-design.md)。8 道无效题改成真有判定条件的题，3 道最水的 edit 换成可变默认参数/浅拷贝/贪婪正则语义 bug，12 道写入题题面只描述症状，20 题标注 1/2/3 难度（6/8/6）。**梯度效度尚未用真实模型验证**，列在第 6 节。 |
| 「20 题够吗？」 | 数量不是问题，有效题数才是。现在 20 题全部有真实判定条件，没有送分题；但要用真实模型验证区分度之后，才谈得上「能力测评」。 |
| 「说好的 hermetic 呢？」 | 只有 CI 推送 GHCR 得到可拉取 digest、且执行与判定都在容器、git 干净时才为 `true`。本地构建镜像是 `false`，已入库证据如实标注 `false`。 |
| 「怎么防作弊？」 | F2P/P2P/hidden 三组独立验收、受保护测试恢复后仍判违规、33 个 node-id 必须被收集、退出码与 JUnit 交叉校验、答案断言与安全三态、gold patch 与 pristine 双重反证、题面不泄漏修复；integrity 与五元组指纹也在。**仍有待修项**：tool 指纹只覆盖 4 个工具、安全调用仍被框架一律拒绝（K-5/K-10），列在第 5 节。 |
| 「`improved` 能复现吗？」 | 不能。旧 baseline 是 `oracle_execution=host`，新口径是 `container`，`compare_reports` 会返回 `incomparable`。而且 `repeat=1`、单模型，比较器当时也没有小样本 `inconclusive` 门禁。 |
| 「评测能代表真实产品吗？」 | 不能。eval 的 loop 没接 retriever/checkpoint/context_window，工具集也不同；结论只说明评测流水线自身的契约（K-10）。 |
| 「为什么没有 `eval-image.ref`？」 | 可拉取 digest 由 CI 以 workflow artifact 形式产出；本地镜像 digest 别人拉不到，写死假值会让 `docker pull` 失败。仓库给了可本地执行的 `docker build` 路径。 |
| 「怎么自己验证？」 | 见[证据 README](evidence/2026-12-10-structural-docker/README.md)：`docker build -f docker/eval.Dockerfile -t bale-eval:local .`，再 `bale eval --suite ... --provider fake --sandbox docker --sandbox-image bale-eval:local`；预期 `0/20 (failed 20, errors 0)`、退出码 1。 |
| 「这些 bug 修了吗？」 | 判定真源（K-1，2026-12-09）与题集有效性（K-4，2026-12-10）已修并有负例/完整性断言；K-5 部分改善（三态审计已接入判定，但指标口径未变）。其余（冻结门禁、Runtime 装配、retry、比较器）仍未修，列在第 5 节。 |
| 「开源协议？」 | MIT，见根目录 `LICENSE` 与 `pyproject.toml` 的 `License-Expression`。 |

## 8. 相关文档

- [评测指南](README.md)：命令、任务格式、报告字段
- [题目设计决策](task-design.md)：20 道题的取舍、外部方法论对照与 2.0.0 改造记录
- [2026-12-10 结构回归证据](evidence/2026-12-10-structural-docker/README.md)：当前可核验产物
- [2026-12-09 结构回归证据（历史作废）](evidence/2026-12-09-structural-docker/README.md)
- [oracle 入容器方案](../eval-hermetic-oracle-plan.md)：设计与遗留边界
- [Eval 重设计方案](design.md)：目标方法论与验收基线
- [CI 工作流](../../.github/workflows/ci.yml)：test / eval-image / structural-regression
