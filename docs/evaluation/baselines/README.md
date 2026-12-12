# 历史 baseline 目录

存放历史评测报告，仅作追溯用途。

| 文件 | 状态 |
|---|---|
| `golden-v1.json` | 历史口径产物（`oracle_execution=host`，2026-11-28）。当前判定已移入容器，与之 `--compare-to` 会判 `incomparable`。保留仅作追溯，不作官方 baseline |
| `.gitkeep` | 目录占位 |

当前版本不再支持 `--freeze-baseline` 冻结新 baseline；需要配对比较时直接用 `--compare-to <report.json>` 指向一份既有报告即可。
