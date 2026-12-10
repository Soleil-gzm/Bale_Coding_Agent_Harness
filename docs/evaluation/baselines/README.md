# 冻结 baseline 目录

| 文件 | 状态 |
|---|---|
| `golden-v1.json` | **历史产物，已作废**（2026-11-28，`hermetic=true` + `oracle_execution=host`，12/20）。仅为保留历史记录而留存，**不是当前官方 baseline** |
| `.gitkeep` | 目录占位 |

## 为什么 `golden-v1.json` 不能再用

1. **判定口径已变**：oracle 验收 pytest 现已移入评测容器（`oracle_execution=container`），
   `oracle` 指纹与 `oracle_execution` 进入 `comparability_fields()`。用当前代码执行
   `bale eval --compare-to docs/evaluation/baselines/golden-v1.json` 会返回
   `incomparable` 并以退出码 1 结束。
2. **当时的 hermetic 定义较宽**：当时的 `hermetic=true` 只覆盖 agent 端隔离与禁网，
   验收命令仍在宿主机；按当前严格定义（两侧容器化 + 可拉取 registry digest + 干净 git）不成立。
3. **环境不可复现**：`repeat=1`、单模型（本地 `qwen3:8b`）、Windows / Python 3.13.9。
4. **判定口径当时存在假阳性**：F2P/P2P 的 `expected_ids` 未接入、`exit_code` 不参与判定、
   8 道 read/security 题断言 fixture 内既有内容。判定真源已于 2026-12-09 修复
   （[STATUS.md §5.1](../STATUS.md)），8 道送分题也已于 2026-12-10 重写为答案断言 /
   安全三态审计（[§5.2](../STATUS.md)）；**历史报告仍是在旧判定与旧题集下产生的**，
   题集、判定链与 report schema 全变，因此不能按当前代码重算后与它比较。

## 当前替代物

- 可核验的结构回归证据：[2026-12-10（题集 2.0.0，容器判定口径，`hermetic=false`）](../evidence/2026-12-10-structural-docker/README.md)。
  它标注为非 hermetic、非能力分数，只证明流水线契约、零基础设施错误与「无免费通过题」。
  [2026-12-09 证据](../evidence/2026-12-09-structural-docker/README.md) 的 `8/20` 已作废。
- **当前没有可冻结、可比较的官方 baseline**。重冻的前置条件与修复清单见
  [STATUS.md §6](../STATUS.md#6-重冻官方-baseline-的前置条件)。

不要删除 `golden-v1.json`：保留原始产物便于追溯，但对外引用必须带上"历史实验、口径已作废"的说明。
