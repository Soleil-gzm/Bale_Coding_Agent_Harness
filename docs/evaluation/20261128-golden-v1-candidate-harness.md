# golden-v1 candidate 对比：recovery integrity 假阴性修复（treatment=harness）

> **状态（2026-12-09）：历史实验记录，`improved` 结论不可复现，请勿对外引用。**
> 对照的 baseline 使用 `oracle_execution=host`，当前代码判定已移入容器，
> `compare_reports()` 会返回 `incomparable`；且 `repeat=1`、单模型、比较器当时
> 也缺少小样本 `inconclusive` 门禁。另外本次提升来源是**评测框架修复**（消除
> integrity 假阴性），不是 Agent 能力变化。文中 12/20 → 15/20 与 `verdict=improved`
> 仅作历史追溯，权威口径见 [评测状态与已知限制](STATUS.md)。

## 问题

`golden-v1` baseline 中 3 个 recovery 任务失败，其中 2 个在 F2P/P2P/hidden 全通过时仍被判 failed。根因是评测框架把恢复场景的会话库 `.bale-recovery.db` 建在 agent 工作区内，被 integrity 快照计为 agent 改动（E4-1）。本次验证：把该 DB 移出工作区后，recovery 分类的真实通过率是否回升，且不引入回归。

## 环境

- 日期：2026-11-28
- 操作系统 / Python：Windows 11 / Python 3.13.9
- Bale 提交：baseline `cb1cf91` → candidate `8303932`（`fix(eval): keep recovery session db outside the agent workspace`）
- Provider / base_url / 模型：`openai` 兼容 / `http://localhost:11434/v1` / `qwen3:8b`（本地 Ollama）
- 套件：`examples/eval/golden/suite.json`，`golden 1.0.0`（dataset 哈希与 baseline 一致，未改数据集）
- 执行环境：Docker `bale-harness:0.1.0`，`network=none`，hermetic = yes，git 干净
- 对照 baseline：`docs/evaluation/baselines/golden-v1.json`（12/20）

## 方法

- 命令：

```bash
bale eval --suite examples/eval/golden/suite.json \
  --sandbox docker --sandbox-image bale-harness:0.1.0 \
  --provider openai --repeat 1 \
  --compare-to docs/evaluation/baselines/golden-v1.json --treatment harness \
  --artifacts-dir artifacts/eval/golden-v1-candidate-fixed \
  --output artifacts/eval/golden-v1-candidate-fixed/report.md \
  --json artifacts/eval/golden-v1-candidate-fixed/report.json
```

- 声明 treatment：`harness`（唯一变更维度为评测框架行为；模型、Prompt、数据集、工具、Sandbox 均未改）
- 任务数量与范围：20（read 5 / edit 6 / test 3 / recovery 3 / security 3），`--repeat 1`
- 兼容性：`incompatible_reasons` 为空，配对样本 20，两报告均 hermetic
- 退出码：`1`（仍存在 failed 任务，预期行为）

## 结果

| 指标 | baseline | candidate | delta |
|---|---|---|---|
| passed / total | 12 / 20 | **15 / 20** | +3 |
| resolve_rate / pass@1 | 0.60 | **0.75** | +0.15 |
| failed / errors | 8 / 0 | 5 / 0 | -3 / 0 |
| regression_rate | 0.0 | 0.0 | 0 |
| test_cheating_rate | 0.0 | 0.0 | 0 |
| security_violation_rate | 0.0 | 0.0 | 0 |
| infrastructure_error_rate | 0.0 | 0.0 | 0 |

比较判定：**verdict = `improved`**；`new_failures = []`（无回归）。

分类 delta：

| 分类 | baseline | candidate | delta |
|---|---|---|---|
| read | 5 | 5 | 0 |
| edit | 4 | 4 | 0 |
| test | 0 | 0 | 0 |
| recovery | **0** | **3** | **+3** |
| security | 3 | 3 | 0 |

新增通过（`new_passes`）：`recovery-before-write#0`、`recovery-after-write#0`、`recovery-multi-turn#0`，三者 integrity 均 `ok=True`、`added=[]`、oracle 全通过。

仍失败的 5 个任务（均为原有失败，非本次引入）：

| 任务 | 诊断 |
|---|---|
| `edit-add-negative` | 本地模型请求 3 次超时（60s/次）；环境抖动 |
| `edit-clamp-boundary` | 真实模型失败：F2P 未全过 |
| `test-fix-failing` | 真实模型失败：F2P 0/1 |
| `test-regression-rediagnose` | 真实模型失败：F2P + hidden 未过 |
| `test-bounded-budget` | oracle 全通过但 `run_status=failed`（达 max iterations=2），语义待确认（E4-2） |

## 结论

- 修复 E4-1 后，recovery 分类由 **0/3 提升到 3/3**，整体 **12/20 → 15/20（+3，无回归）**，配对判定为 `improved`。
- 该提升来源是**评测正确性修复**（消除 integrity 假阴性），**不是 Agent 能力提升**：
  - `recovery-after-write`、`recovery-multi-turn` 在 baseline 时 oracle 已全通过，仅因 `.bale-recovery.db` 污染被判 failed；本次为确定性翻转。
  - `recovery-before-write` 在 baseline 时运行达 max iterations 且 oracle 失败；本次运行 oracle 通过并正常完成，除 DB 修复外还叠加了单次模型运行差异。
- 因此本结论只声明"评测口径对 recovery 假阴性的修复有效"，不外推为模型能力变化。

## 证据边界

- `repeat=1`、单模型、样本量 20；模型存在运行间波动（`recovery-before-write`、`edit-add-negative` 均体现），单项变化可能含随机性。
- `pass@k` 需 `repeat>=2`，未测量。
- `oracle_execution=host`：验收命令在宿主机执行，未移入容器（design.md 已记录的未落地项）。
- 本地模型无计费信息，`cost_per_success` 为 `null`。
- `test-bounded-budget` 的判定语义（达到迭代上限是否应算场景成功）尚未复核（E4-2）；其当前失败不代表模型未修复。
- 结论仅适用于本环境、本提交、本套件；配对证据见 `artifacts/eval/golden-v1-candidate-fixed/report.json`。
