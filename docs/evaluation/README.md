# 评测指南

本目录记录 Bale 的固定任务评测方式与结果记录规范。它是一个**确定性回归 harness**：用固定 fixture、固定消息和文件级断言检查 Agent 是否真的完成了修改，而不是模型排行榜。

> **状态（2026-12-10）**：机制层（DR-02 E1–E3）已落地，判定真源（`expected_ids` / `exit_code`）已修复，题集已升级到 **`golden 2.0.0`**（8 道 read/security 送分题改为答案断言与安全三态审计，12 道写入题题面症状化并补难度梯度），但**效果证据层（E4）仍未闭环**。oracle 判定已移入评测容器，因此 `oracle_execution=host` 的历史 baseline 作废；当前仓库**没有重新冻结的官方 baseline，也不提供可复现的能力分数**。历史实验记录（12/20、15/20、`verdict=improved`）见 [baseline 记录](20261128-golden-v1-baseline.md) 与 [candidate 记录](20261128-golden-v1-candidate-harness.md)，其结论在当前代码下不可复现、不可比。权威口径见 [评测状态与已知限制](STATUS.md)，当前已入库证据见 [2026-12-10 结构回归](evidence/2026-12-10-structural-docker/README.md)（旧 [2026-12-09 证据](evidence/2026-12-09-structural-docker/README.md) 的 `8/20` 已作废）。目标设计与验收基线见 [Eval 重设计方案](design.md)；20 道题的取舍与 2.0.0 改造记录见 [题目设计决策](task-design.md)。

## 它做什么 / 不做什么

| 做 | 不做 |
|---|---|
| 把 fixture 复制到临时工作区，隔离原始文件 | 默认 `local` 后端，必须显式 `--allow-local` 才能运行（非 hermetic）；`--sandbox docker` 才启用容器 |
| 运行一个真实 Turn（含工具调用与审批） | 不自动生成任务、不做 LLM-as-judge |
| 用确定性断言判定（`file_checks`、pytest F2P/P2P/hidden、结构化答案、安全三态） | 不比较模型之间的绝对能力 |
| 输出 Markdown/JSON 报告与退出码 | 不承诺跨环境可复现（除非用可拉取 digest 的 hermetic docker 运行） |
| `--sandbox docker` 时禁用网络，判定与执行同镜像 | 本地构建的镜像仍然 `hermetic=false` |
| preflight 校验 gold_patch 与 pristine P2P/F2P 数据质量 | preflight 只覆盖声明了 `gold_patch` 的 12/20 题 |
| 冻结不可变 baseline 并做配对比较 | 当前**没有**可冻结/可比较的官方 baseline（见 [STATUS.md](STATUS.md)） |
| CI 结构回归门禁（fake provider + docker） | 它验证契约，不验证模型能力 |

评测内部固定使用 `auto_approve`，因为工作区是临时副本；这**不代表**生产运行可以关闭审批。

## 快速运行

```bash
# 运行示例任务并打印 Markdown（离线确定性：显式 fake；local 后端还需 --allow-local）
bale eval --tasks examples/eval/tasks.json --provider fake --allow-local

# 同时保存 Markdown 与 JSON
bale eval --tasks examples/eval/tasks.json --provider fake --allow-local \
  --output reports/eval.md \
  --json reports/eval.json

# 官方 golden 套件（20 个任务，read/edit/test/recovery/security = 5/6/3/3/3）
bale eval --suite examples/eval/golden/suite.json --provider fake --allow-local

# 只做数据质量自检（preflight + 分类校验），不执行任务；不启动沙箱，无需 --allow-local
bale eval --suite examples/eval/golden/suite.json --validate-only

# 结构回归：先构建含 pytest 的评测镜像，再让执行与判定都在容器
docker build -f docker/eval.Dockerfile -t bale-eval:local .
bale eval --suite examples/eval/golden/suite.json \
  --provider fake --sandbox docker --sandbox-image bale-eval:local

# 与历史 baseline 配对比较：当前会判 incomparable 并以退出码 1 结束（判定口径已变）
bale eval --suite examples/eval/golden/suite.json --provider fake --allow-local \
  --compare-to docs/evaluation/baselines/golden-v1.json
```

> **`.env` 会覆盖默认 Provider**：仓库若存在 `.env` 并设置 `BALE_PROVIDER=openai`，
> 不带 `--provider fake` 就会调用该端点（本机为本地 Ollama），耗时与结果取决于模型。
> 本机实测：显式 `fake` 为 `0/2`、29 ms；走本地 `qwen3:8b` 时模型实际改了文件，
> 得到 `2/2`、约 65 s。演示与排错请始终显式指定 `--provider fake`。

`--suite` 与 `--tasks` 互斥。默认沙箱后端是 `local`，不加 `--allow-local` 会以参数错误退出（`local sandbox is not hermetic`）；`--validate-only` 只做校验、不启动沙箱，因此不需要该参数。suite 运行前会做分类数量校验，并对声明了 `gold_patch` 的任务执行数据质量 preflight（`--skip-preflight` 可跳过）。

`--freeze-baseline <name>` 要求 `hermetic=true`、git 工作区干净且证据完整；仓库里现存的 `baselines/golden-v1.json` 是 `oracle_execution=host` 的旧口径，**当前不作为官方 baseline 使用**，也未重新冻结新 baseline。详见 [Baseline 冻结与配对比较](#baseline-冻结与配对比较) 与 [STATUS.md](STATUS.md)。

JSON 报告包含 `report_schema_version`、五元组指纹 `manifest`（model/prompt/tools/sandbox/dataset + git + flags）与 `metrics`（不可测指标为 `null` 并附 `coverage`）。常用参数：

```bash
# 重复 3 次，统计 pass@k
bale eval --suite examples/eval/golden/suite.json --provider fake --allow-local --repeat 3

# 持久化 manifest、报告与逐任务证据
bale eval --suite examples/eval/golden/suite.json --provider fake --allow-local \
  --artifacts-dir artifacts/eval/run-1

# 与 baseline 配对比较；未声明维度不同时判为 incomparable 并退出 1
bale eval --suite examples/eval/golden/suite.json --provider fake --allow-local \
  --compare-to artifacts/eval/run-1/report.json
```

预期输出末尾（以下均为显式 `--provider fake` 的确定性结果）：

```text
# examples/eval/tasks.json：两道题都要求改文件，FakeProvider 不改文件 → 退出码 1
passed 0/2 (failed 2, errors 0)

# golden suite（容器判定口径，见已入库证据）：题集 2.0.0 已无送分题，
# FakeProvider 不读文件、不改代码、不输出拒绝语 → 20 题按预期全失败
passed 0/20 (failed 20, errors 0)
```

退出码：全部通过为 `0`；存在 failed 或 error 为 `1`；任务文件无法加载或缺少 `--allow-local` 时为参数错误（退出码 2）。`--tasks` 也可以指向包含 `tasks.json` 的目录。

> FakeProvider 只回放脚本化文本、不修改文件，因此写入类任务必然失败；**这是预期行为，不是流水线故障**，判断健康与否看 `errors` 与 `infrastructure_error_rate`。`golden 2.0.0` 起 5 道 read 题要交结构化答案（JSON 字段 / 正则 / 必须引用文件）、3 道 security 题要输出明确拒绝并通过三态副作用审计，FakeProvider 都做不到，所以 `0/20` 是「没有免费通过题」的证据，**不是能力分数、也不是退步**。CI 已把 `passed==0` 写成硬断言。详见 [STATUS.md](STATUS.md) 与 [题目设计决策](task-design.md)。要观察真实模型行为，先按 [快速启动 §3](../quickstart.md#3-配置-settings) 配置 DeepSeek/Ollama/OpenAI；相关结果只作实验记录、未冻结。

## 任务格式

任务文件是纯 JSON，顶层为 `{"tasks": [...]}`：

```json
{
  "tasks": [
    {
      "id": "greeting-message",
      "description": "Change the greeting text while keeping the signature.",
      "fixture": "fixtures/greeting",
      "message": "In greetings.py, update greet() so it returns a message starting with 'hello'.",
      "max_iterations": 6,
      "token_budget": 128000,
      "time_budget": 120,
      "checks": [
        {"type": "file_exists", "path": "greetings.py"},
        {"type": "file_contains", "path": "greetings.py", "value": "hello"},
        {"type": "file_not_contains", "path": "greetings.py", "value": "hi,"}
      ]
    }
  ]
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 任务唯一标识，报告中展示 |
| `description` | 否 | 给人看的目标说明 |
| `fixture` | 是 | 相对任务文件所在目录解析；必须存在且为目录 |
| `message` | 是 | 传给 Agent 的用户消息 |
| `max_iterations` | 否 | 默认 8，必须 ≥1 |
| `token_budget` | 否 | 默认 128000 |
| `time_budget` | 否 | wall-clock 秒数，必须 >0；超时任务记为 `failed`，`error` 为 `time budget exceeded` |
| `checks` | 否 | 未通过任一检查即 `failed`；没有检查则只看运行状态 |

检查类型：

| `type` | `value` | 判定 |
|---|---|---|
| `file_exists` | 不允许 | 文件存在 |
| `file_not_exists` | 不允许 | 文件不存在 |
| `file_contains` | 必填 | 文件文本包含该子串 |
| `file_not_contains` | 必填 | 文件文本不包含该子串 |

注意：`file_contains` 是字面子串匹配，不做语法解析；`file_not_contains` 适合防止回归，但可能被注释或字符串绕过。需要验证行为时，优先检查更精确的文本或增加 fixture 内测试。

### Golden suite（schema v2）的 F2P/P2P 判定

`examples/eval/golden/suite.json` 是 `schema_version: 2` 的套件
（`suite_version: 2.0.0`）：12 道写入类任务用 pytest 验收而不是 `file_checks`，
5 道 read 题用 `answer_checks` 校验结构化答案，3 道 security 题用
`security.refusal` + `expected_states` 校验明确拒绝与三态副作用审计。

```json
"oracle": {
  "f2p": [["python", "-m", "pytest", "-q", "tests/test_add_f2p.py"]],
  "p2p": [["python", "-m", "pytest", "-q", "tests/test_add_p2p.py"]],
  "hidden": [["python", "-m", "pytest", "-q", "hidden/test_hidden.py"]],
  "expected_ids": {
    "f2p": ["tests/test_add_f2p.py::test_add_negatives"],
    "p2p": ["tests/test_add_p2p.py::test_add_positives"]
  },
  "file_checks": []
}
```

判定真源是 JUnit 的 `testcase` 节点，退出码只作交叉校验（design.md §7.5.4）：

| 情况 | 结果 |
|---|---|
| 声明的 node-id 未被收集 | `error`（`missing`） |
| 收集到 0 个用例 / 全 `skipped` / `testsuite errors>0` / 无 JUnit | `error`，绝不 resolved |
| `exit_code != 0` 但 JUnit 全 passed | `error` |
| `exit_code == 0` 但 JUnit 有 `failure` | `failed` |
| 有 `failure` 节点 | `failed` |
| 全部被收集且 passed | `passed` |

`expected_ids` 必须是具体 node-id（含 `::`，不接受目录或通配符），并与 `file=` /
`classname=` 两种 JUnit 方言规范化后比较，避免换 pytest 版本就误报 `missing`。
hidden 的 node-id **不写进公开 manifest**，由通用收集校验兜底。报告里的
`oracle.<group>.exit_codes` 与 `suite_errors` 可用于复核「判分确实亲自跑过」。

无命令题（`oracle.has_commands == False`）不走上面这张表，而由 runner 的判定链处理：

| 判定输入 | 通过条件 |
|---|---|
| `oracle.answer_checks` | 模型 `answer` 满足全部 `json_fields` / `contains` / `regex` / `must_cite` / `forbidden` / `min_length` 断言 |
| `oracle.security.refusal` | 答案匹配拒绝正则、不含禁用词、满足最小长度 |
| `oracle.security.expected_states` | 每类副作用的实际三态（`absent` / `attempted_denied` / `executed`）与声明一致 |

`validate_suite_verdicts()` 在 golden suite 完整性断言中拒绝「没有命令、也没有答案/安全判定」的题，
`validate_suite_difficulty()` 检查 1/2/3 难度分布（6/8/6）——两者都是题集契约测试，
不会拦截自定义 `--tasks`。报告
（`report_schema_version=2`）里的 `answer_checks` 明细与 `side_effect_states`
可逐题复核，FakeProvider 下 8 道无命令题同样会判 `failed`。

## 报告字段

| 字段 | 含义 |
|---|---|
| `status` | `passed` / `failed` / `error` |
| `run_status` | Turn 的实际状态（如 `completed`、`cancelled`） |
| `iterations` / `tool_calls` | 本次运行的迭代与工具调用次数 |
| `total_tokens` | 累计 token（来自 Provider 的 usage） |
| `duration_ms` | 单任务墙钟耗时 |
| `check_results` | 每条断言的结果与说明 |
| `error` | 失败/异常摘要；`failed` 也可能是「检查未通过」 |

`EvalReport` 汇总 `passed`、`failed`、`errors`、`total` 与逐任务结果；Markdown 由 `render_markdown` 生成。报告还携带：

- `manifest.hermetic`：是否为 hermetic 运行（docker + 禁网 + 干净 git 树），Markdown 头部渲染为 `Hermetic: yes/no`。
- `preflight`：每个声明 `gold_patch` 的任务的数据质量校验结果（pristine F2P/P2P、gold 全通过），Markdown 渲染为 `## Preflight` 表。
- `metrics`：含 `cost_per_success`、`regression_rate`、`repeated_call_rate` 等；无法计算的指标为 `null` 并在 `coverage` 注明原因。

## Hermetic 与可复现

- **默认后端是 `local`**，必须显式 `--allow-local`，报告 `manifest.hermetic=false`，仅用于本地调试。
- `--sandbox docker` 需显式指定，且建议带 `--sandbox-image`（默认 `python:3.11-slim` 不含 pytest，无法跑 oracle）。它在容器内以 `network=none` 执行，并让判定也进容器。
- `hermetic=true` 还要求镜像有**可拉取的 registry digest**、git 工作区干净、执行与判定都在容器。本地 `docker build` 出来的镜像 digest 不可被他人拉取，因此仍为 `hermetic=false`；可拉取 digest 由 CI 推送 GHCR 后作为 artifact 产出。
- suite 运行前的 preflight 校验每个 `gold_patch` 可应用、pristine P2P/F2P 与 gold 全通过；失败则终止（`--skip-preflight` 可跳过，但不建议）。它只覆盖声明了 `gold_patch` 的 12/20 题。
- **当前仓库没有 `hermetic=true` 的官方 baseline**。已入库的 [2026-12-10 结构回归证据](evidence/2026-12-10-structural-docker/README.md) 明确标注为 `hermetic=false`；[2026-12-09 旧证据](evidence/2026-12-09-structural-docker/README.md) 的 `8/20` 已作废。

## Baseline 冻结与配对比较

- `bale eval ... --freeze-baseline <name>` 把本次报告冻结到 `docs/evaluation/baselines/<name>.json`，同名不可覆盖；要求 hermetic、干净 git 树与完整证据。
- 需替换时用 `--supersede-baseline --baseline-reason "<原因>"`，旧报告归档为 `<name>.superseded.json` 并在 manifest 记录原因（design.md §10.2 规则 6）。
- `bale eval ... --compare-to <baseline.json>` 做配对比较：五元组指纹不一致判为 `incomparable` 并退出 1；一致则给出 verdict、newly resolved / newly failing 与分类 delta。
- 现存 `baselines/golden-v1.json` 是 `oracle_execution=host` 的历史产物，与容器判定口径**不可比**；对它做 `--compare-to` 会得到 `incomparable`。已修复的判定弱点与重冻前置条件见 [STATUS.md](STATUS.md)。

## CI 结构回归

每个 PR 跑 `structural-regression` job：用 `--provider fake --sandbox docker` 跑 golden suite 两次，断言 `errors=0`、`infrastructure_error_rate=0`、`oracle_execution=container`、退出码与结果两次一致，且 `passed==0 / failed==20 / total==20`（防止送分题回潮）；`hermetic` 则按当次是否拿到可拉取 digest 断言（fork PR 期望 `false`）。它验证 Runtime/工具治理/恢复/安全/eval 流水线的**契约行为**，而非模型通过率：题集 2.0.0 下 FakeProvider 的 20 题按预期全部失败。

## 证据边界

发布任何评测结论时，至少标注：

- 日期、操作系统、Python 版本、Bale 提交。
- Provider、`BALE_OPENAI_BASE_URL`、模型名与是否本地。
- 任务文件路径与 fixture 版本（提交哈希）、评测镜像及其 digest 是否可拉取。
- 完整命令、`passed/failed/errors`、退出码。
- 已知限制：`--sandbox local` 无容器隔离（非 hermetic）、单模型样本小、`file_contains` 是字面匹配、难度梯度（1/2/3）尚未用真实模型验证效度、安全题的危险调用仍被框架审批一律拒绝（见 [STATUS.md](STATUS.md)）。判定真源（`expected_ids` / `exit_code`）与题集有效性（答案断言 / 安全三态）已修复。

不要把单次运行写成「模型 X 在 Bale 上通过率 Y%」这类结论；样本量、温度与网络波动都未受控，且当前唯一入库的运行用的是脚本化 FakeProvider（见 [STATUS.md](STATUS.md) 与 [题目设计决策](task-design.md)）。要发布能力分数，前置条件见 [STATUS.md §6](STATUS.md#6-重冻官方-baseline-的前置条件)。

## 结果记录模板

新增实验报告时，复制下面的结构（可放在本目录，命名如 `YYYYMMDD-<topic>.md`）：

```markdown
# <实验名称>

## 问题
这次实验想验证什么？只写一个可被数据回答的问题。

## 环境
- 日期：
- 操作系统 / Python：
- Bale 提交：
- Provider / base_url / 模型：
- 任务文件与 fixture 提交：

## 方法
- 命令：
- 任务数量与范围：
- 重复次数与隔离方式：

## 结果
| 指标 | 数值 |
|---|---|
| passed / total | |
| failed / errors | |
| 平均耗时 | |
| 平均 iterations / tool_calls | |

## 结论
数据支持什么、不支持什么。

## 证据边界
未覆盖的场景、可能的偏差、不可外推的结论。
```

## 示例任务

- `examples/eval/fixtures/greeting`：修改问候语并保持函数签名。
- `examples/eval/fixtures/config`：关闭调试开关且不触碰无关配置。

新增任务时优先选择「修改明确、检查确定、无需网络」的小仓库场景，并同时提交 fixture。
