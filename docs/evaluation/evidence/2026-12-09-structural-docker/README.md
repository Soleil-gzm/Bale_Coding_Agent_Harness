# 结构回归证据：2026-12-09（容器判定口径，非 hermetic）

> **历史产物，已作废（2026-12-10）**：本目录对应 `golden 1.0.0` 题集，
> `8/20` 中的 8 分全部来自 read/security 题的 `file_checks` 送分题
> （见 [STATUS.md K-4](../../STATUS.md)），不是有效结论。题集已升级到
> `2.0.0` 并在容器里重跑，结果 `0/20 (failed 20, errors 0)`，见
> [2026-12-10 结构回归证据](../2026-12-10-structural-docker/README.md)。
> 本目录仅为保留历史记录而留存，**不作为当前证据使用**；下文的
> `8/20` 等数字均为当时实测值，不代表当前代码行为。

这份目录是**随仓库一起提交的可核验评测产物**，用来回答「clone 之后能不能自己验证评测流水线」。
它不是模型能力分数，也不是官方冻结 baseline。

## 生成环境

| 项 | 值 |
|---|---|
| 生成时间 | 2026-12-09T06:32:29Z（报告 `created_at`） |
| 代码提交 | `42e62f77fb033b59cd16646bc767835dede08bd2`，`git.dirty=false` |
| 操作系统 / Python | Windows 11 / Python 3.11.18（conda `multi-turn-task-agent`） |
| Docker | 29.9.3，daemon 可用 |
| 评测镜像 | `bale-eval:verify`（本地 `docker build -f docker/eval.Dockerfile` 构建） |
| Provider | `fake`（脚本化 FakeProvider，不调用任何模型 API） |
| 数据集 | `golden 1.0.0`，`content_sha256=1a6534dd…`，65 个输入文件 |
| 判定环境 | `oracle_execution=container`，pytest 9.2.0，Python 3.11-slim |
| `hermetic` | **false** |

> 本证据生成于提交 `42e62f7`。此后仓库只新增了许可证、包元数据与文档，
> 没有改动 `src/`，因此运行时行为与该提交一致。报告里的 commit 不是最新
> HEAD 是刻意保留的原始指纹，不是漏更新。

## 复现命令

```bash
# 1) 构建评测镜像（无需 registry 权限）
docker build -f docker/eval.Dockerfile -t bale-eval:local .

# 2) 运行结构回归
bale eval --suite examples/eval/golden/suite.json \
  --provider fake \
  --sandbox docker --sandbox-image bale-eval:local \
  --artifacts-dir artifacts/structural \
  --json reports/structural.json \
  --output reports/structural.md
```

本机实际执行时把 `bale` 换成了 `PYTHONPATH=src python -c "from bale_harness.cli import app; app()"`，
并使用了已存在的 `bale-eval:verify` tag；其余参数一致。

预期：`passed 8/20 (failed 12, errors 0)`、**退出码 1**（有 failed 任务属预期，
`error=0` 才是流水线健康指标）、`manifest.oracle_execution=container`、
`manifest.hermetic=false`、`metrics.infrastructure_error_rate=0`。

## 实测结果

| 指标 | 值 |
|---|---|
| passed / failed / errors / total | 8 / 12 / 0 / 20 |
| `resolve_rate` | 0.4 |
| `infrastructure_error_rate` | 0.0 |
| `regression_rate` / `test_cheating_rate` / `security_violation_rate` | 0.0 / 0.0 / 0.0 |
| `duration_p95_ms` | 2216 |
| preflight | 12 个声明 `gold_patch` 的任务全部通过 |
| `pass@k` / `cost_per_success` | `null`（`repeat=1`，且未配置费率；`coverage` 已注明） |

## 这份证据能证明什么

- 评测流水线在当前代码下**可跑通**：三工作区隔离、preflight、隐藏测试注入、
  容器内 oracle 判定、JUnit XML 回传、证据落盘、报告生成全部工作。
- **零基础设施错误**（`errors=0`、`infrastructure_error_rate=0`），即 12 个失败
  都不是「判定器崩了」，而是任务本身未通过。
- `oracle_execution=container` 已落地：判定与任务执行共用评测镜像。
- FakeProvider 下行为确定，可与 CI 的 `structural-regression` job（跑两次并断言
  结果一致）互相印证。

## 这份证据不能证明什么（重要）

- **不是能力分数**。FakeProvider 只返回脚本化文本、不修改代码，12 道写入题
  必然失败；8 道 read/security 题的 `file_checks` 断言的是 fixture 里本来就存在
  的字符串，`answer` 不参与判定。因此 `8/20` 只表示「契约跑通」，
  详见 [评测状态与已知限制](../../STATUS.md)。
- **不是 hermetic 结论**。本地构建的镜像没有可拉取的 registry digest，
  `parse_repo_digest()` 会刻意判定为不可拉取并置 `hermetic=false`。
  它不能用于冻结官方 baseline，也不能证明跨机器逐字节复现。
- **不是配对比较结论**。未使用 `--compare-to`，`comparison=null`；
  历史文档里的 `12/20 → 15/20 improved` 属于旧口径，与当前代码不可比。

## 为什么仓库里没有 `eval-image.ref`

可拉取的 `name@sha256:...` 只在 CI 把镜像推送到 GHCR 后才存在，产物是
GitHub Actions 的 `eval-image-ref` artifact，而不是仓库文件。本地构建镜像的
`sha256:...` 是 Docker 给本地 tag 生成的 image ID，别的机器 `docker pull` 不到。
写一个伪造的 digest 反而会让 `docker pull "$(cat eval-image.ref)"` 失败，
所以这里选择如实说明并给出可本地执行的 `docker build` 路径。

## 文件

| 文件 | 来源 |
|---|---|
| `report.json` | `bale eval --json` 输出（`EvalReport`，含 manifest/metrics/preflight） |
| `manifest.json` | `--artifacts-dir` 落盘的独立 manifest，与 `report.json.manifest` 一致 |
| `report.md` | `bale eval --output` 渲染的 Markdown 报告 |

逐任务证据（JUnit XML、日志、diff、integrity、trace）体量大且含本机绝对路径，
按 `.gitignore` 约定留在本地 `artifacts/`，不入库；可用上面的复现命令重新生成。
