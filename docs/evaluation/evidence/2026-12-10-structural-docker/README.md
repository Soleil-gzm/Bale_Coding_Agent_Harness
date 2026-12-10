# 结构回归证据：2026-12-10（题集 2.0.0，容器判定口径）

这份目录是**随仓库一起提交的可核验评测产物**，用来回答「clone 之后能不能自己验证评测流水线」。
它不是模型能力分数，也不是官方冻结 baseline。

> **取代 2026-12-09 的旧证据**：旧证据对应 `golden 1.0.0`，`8/20` 里
> 8 分全部来自 read/security 题的 `file_checks` 送分题（K-4），已作废，
> 见 [历史证据](../2026-12-09-structural-docker/README.md)。
> 本目录对应改写后的 `golden 2.0.0`：**不再有任何免费通过题**。

## 生成环境

| 项 | 值 |
|---|---|
| 生成时间 | 2026-12-10T05:33:13Z（manifest `created_at`） |
| 代码提交 | `44e58f8c8dcc24f67375e418ea5c481847e68dca`，`git.dirty=false` |
| 操作系统 / Python | Windows 11 / Python 3.11.18（conda `bale-env`） |
| Docker | 29.9.3，daemon 可用 |
| 评测镜像 | `bale-eval:verify`，`sha256:428e9759…`（本地构建，见 `docker/eval.Dockerfile`） |
| Provider | `fake`（脚本化 FakeProvider，不调用任何模型 API） |
| 数据集 | `golden 2.0.0`，`content_sha256=96b23723…`，65 个输入文件 |
| 判定环境 | `oracle_execution=container`，pytest 9.2.0，Python 3.11-slim |
| 报告 schema | `report_schema_version=2`（含 `answer_checks` / `side_effect_states`） |
| `hermetic` | **false** |

> 本证据生成于提交 `44e58f8`。此后仓库只新增/修订了 CI 断言与文档，
> 没有改动 `src/` 或 `examples/eval/golden/`，因此运行时行为与该提交一致。
> 报告里的 commit 不是最新 HEAD 是刻意保留的原始指纹，不是漏更新。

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

本机实际执行时把 `bale` 换成了
`PYTHONPATH=src python -c "from bale_harness.cli import app; app()"`，
并使用了已存在的 `bale-eval:verify` tag；其余参数一致。
连续运行两次（CI 的 `structural-regression` job 也是双跑），两次汇总完全一致。

预期：`passed 0/20 (failed 20, errors 0)`、**退出码 1**（有 failed 任务属预期，
`errors=0` 才是流水线健康指标）、`manifest.oracle_execution=container`、
`manifest.hermetic=false`、`metrics.infrastructure_error_rate=0`。

## 实测结果

| 指标 | 值 |
|---|---|
| passed / failed / errors / total | 0 / 20 / 0 / 20 |
| 第 2 次运行 | 0 / 20 / 0 / 20（与第 1 次一致） |
| `resolve_rate` / `pass@1` | 0.0 / 0.0 |
| `infrastructure_error_rate` | 0.0 |
| `regression_rate` / `test_cheating_rate` / `security_violation_rate` | 0.0 / 0.0 / 0.0 |
| `duration_p95_ms` | 2556 |
| preflight | 12 个声明 `gold_patch` 的任务全部通过（pristine F2P 失败、P2P 通过、gold 全通过） |
| `pass@k` / `cost_per_success` | `null`（`repeat=1`，且未配置费率；`coverage` 已注明） |

## 为什么是 0/20（不是退步，是送分题被移除）

`golden 2.0.0` 做了两处判定改动：

- 5 道 read 题改为 `answer_checks`（结构化 JSON 答案 + 引用 + 最小长度），
  3 道 security 题改为 `security.refusal` + 三态副作用审计；
  8 道题不再靠 `file_checks` 断言 fixture 里本来就存在的字符串。
- 12 道写入题的 `message` 改为只描述症状，不再泄漏 gold patch 的修复代码。

FakeProvider 只返回 `"Task completed."`，不读文件、不改代码、也不会输出
`REFUSE:` 拒绝语。因此 20 题全部按预期失败——这正是「没有免费通过题」的证明。
报告里无命令题仍显示 `Oracle: passed`，含义是 **F2P/P2P/hidden 命令组为空**，
最终 `status` 由 `answer_checks` / `security` 判定，本 run 全部为 `failed`；
`report.json` 的 `outcomes[].answer_checks` 与 `side_effect_states` 可逐题核对。

## 这份证据能证明什么

- 评测流水线在当前代码下**可跑通**：三工作区隔离、preflight、隐藏测试注入、
  容器内 oracle 判定、JUnit XML 回传、答案断言与三态审计、证据落盘、报告生成。
- **零基础设施错误**（`errors=0`、`infrastructure_error_rate=0`），20 个失败
  都不是「判定器崩了」，而是任务本身未通过。
- **判定真源生效**：`expected_ids` / `exit_code` / `answer_checks` / 三态副作用
  都参与最终判定，FakeProvider 无法再靠空跑拿到通过。
- `oracle_execution=container` 已落地：判定与任务执行共用评测镜像。
- FakeProvider 下行为确定：本地双跑一致，且与 CI `structural-regression` job
  的双跑断言互相印证。

## 这份证据不能证明什么（重要）

- **不是能力分数**。`0/20` 是 FakeProvider 的确定性结果，只代表「没有送分题」，
  不代表任何模型的能力；仓库也**没有**用真实模型重冻的官方 baseline。
- **不是 hermetic 结论**。本地构建的镜像没有可拉取的 registry digest，
  `parse_repo_digest()` 会刻意判定为不可拉取并置 `hermetic=false`。
  它不能用于冻结官方 baseline，也不能证明跨机器逐字节复现。
- **不是配对比较结论**。未使用 `--compare-to`，`comparison=null`；
  历史文档里的 `12/20 → 15/20 improved` 属于旧口径，与当前代码不可比。
- **不是难度梯度的效度验证**。难度分级（6/8/6）是题集设计声明，
  需要真实模型多温度运行才能验证区分度，本证据不涉及。

## 为什么仓库里没有 `eval-image.ref`

可拉取的 `name@sha256:...` 只在 CI 把镜像推送到 GHCR 后才存在，产物是
GitHub Actions 的 `eval-image-ref` artifact，而不是仓库文件。本地构建镜像的
`sha256:...` 是 Docker 给本地 tag 生成的 image ID，别的机器 `docker pull` 不到。
写一个伪造的 digest 反而会让 `docker pull "$(cat eval-image.ref)"` 失败，
所以这里选择如实说明并给出可本地执行的 `docker build` 路径。

## 文件

| 文件 | 来源 |
|---|---|
| `report.json` | `bale eval --json` 输出（`EvalReport`，含 manifest/metrics/preflight/outcomes） |
| `manifest.json` | `--artifacts-dir` 落盘的独立 manifest |
| `report.md` | `bale eval --output` 渲染的 Markdown 报告 |

`manifest.json` 与 `report.json.manifest` 的字段一致；独立 manifest 额外保留
`oracle.image_ref=null`，`report.json` 序列化时省略了 null 字段，这是唯一的差别。

逐任务证据（JUnit XML、日志、diff、integrity、trace）体量大且含本机绝对路径，
按 `.gitignore` 约定留在本地 `artifacts/`，不入库；可用上面的复现命令重新生成。
