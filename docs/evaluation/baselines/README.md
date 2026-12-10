# 冻结 baseline 目录

存放由 `bale eval --freeze-baseline <name>` 冻结的官方评测基线报告。

| 文件 | 状态 |
|---|---|
| `golden-v1.json` | 历史口径产物（`oracle_execution=host`，2026-11-28）。当前判定已移入容器，与之 `--compare-to` 会判 `incomparable`。保留仅作追溯，不作官方 baseline |
| `.gitkeep` | 目录占位 |

冻结条件：`manifest.hermetic=true`、git 工作区干净、`errors==0`、证据完整；同名不可覆盖，替换需 `--supersede-baseline --baseline-reason "<原因>"`。详见 [评测指南](../README.md#baseline-冻结与配对比较)。
