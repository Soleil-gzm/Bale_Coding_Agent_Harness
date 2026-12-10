# 离线演示指南（无需 API Key）

面向面试 / 评审现场：**不调用任何模型 API、不依赖网络、不需要 Docker 也能演示**
（Docker 沙箱是可选加演）。所有输出确定可复现，避免现场因为模型抖动卡住。

> 演示里所有路径写在 `.bale-demo/`，该目录已被 `.gitignore` 排除，
> 不会污染仓库或触发评测的 `git.dirty` 判定。

## 0. 前置准备

```bash
# 使用 conda 环境 bale-env（或任意已安装本包的 venv）
python -m pip install --no-deps .

# 关键：显式指定 fake。仓库根目录若存在 .env 且设置了
# BALE_PROVIDER=openai，会覆盖默认值并真的去调用本地 Ollama。
export BALE_PROVIDER=fake

WORK="$PWD/.bale-demo"
mkdir -p "$WORK/ws"
printf 'def greet(name):\n    return f"hi, {name}"\n' > "$WORK/ws/greetings.py"
SID="11111111-1111-1111-1111-111111111111"
```

未安装 CLI 时，也可把下面的 `bale` 换成源码直跑：

```bash
alias bale='PYTHONPATH=src python -c "from bale_harness.cli import app; app()"'
```

## 1. 契约与入口（30 秒）

```bash
bale turn --message "Inspect the repository" --workspace "$WORK/ws" --token-budget 4096
```

展示 `Turn` 的严格 Pydantic 契约（UUID、非空 message、workspace、预算），
以及 CLI 与 `POST /v1/turns` 复用同一 `build_turn()` 的设计。

## 2. 运行时全链路（1 分钟）

```bash
bale run --message "Inspect greetings.py" --workspace "$WORK/ws" \
  --session-db "$WORK/sessions.db" --session-id "$SID" \
  --trace "$WORK/trace.jsonl" --yes

bale search --workspace "$WORK/ws" --query "greet" --limit 3

bale session list --session-db "$WORK/sessions.db"
bale session show --session-db "$WORK/sessions.db" --session-id "$SID"
bale trace --trace "$WORK/trace.jsonl" --limit 3
bale report --session-db "$WORK/sessions.db" --session-id "$SID" \
  --trace "$WORK/trace.jsonl" --output "$WORK/report.md"

bale undo --workspace "$WORK/ws" --session-db "$WORK/sessions.db" \
  --session-id "$SID" --yes
```

这段依次产出：SQLite Session、JSONL Trace（含 span 树）、BM25 检索命中、
只读 Markdown 报告、`ShadowGit` 快照与 `undo` 恢复。默认 FakeProvider 立即
返回 `Task completed.`，因此没有工具调用和文件改动——**这是预期行为**，
它演示的是入口、状态与证据管线，不是模型能力。

## 3. 真实的工具调用与 Diff（重点）

上面的 CLI 用默认 FakeProvider 不会产生工具调用。要看**审批 + 写入 + 快照**
的真实闭环，运行脚本化演示：

```bash
PYTHONPATH=src python examples/demo/scripted_run.py
```

它把三段 `ModelResponse` 预先写定：`read_file` → `write_file` → 结束，
全部经过真实 `ToolRegistry`。输出示例：

```json
{
  "status": "completed",
  "iterations": 3,
  "tool_calls": 2,
  "checkpoints": ["5fea3936537..."],
  "diff": "diff --git a/greetings.py ... -return f\"hi, {name}\" +return f\"hello, {name}\"",
  "file_after": "def greet(name):\n    return f\"hello, {name}\"\n"
}
```

脚本有自检，失败会以非零状态退出；`tests/test_demo_script.py` 把它纳入 CI。

> **审批模型值得主动讲**：`PolicyApprover` 是 fail-safe 的——没有 decider 时
> 写/执行一律拒绝；`approve_all` 的含义是「连只读也要人工批准」，不是「自动批准」。
> 脚本里显式传入 `auto_approve` decider，等价于 CLI 的 `--yes`。

## 4. Docker 沙箱与容器内判定（可选加演）

需要本机 Docker daemon 可用：

```bash
docker build -f docker/eval.Dockerfile -t bale-eval:local .

bale eval --suite examples/eval/golden/suite.json \
  --provider fake --sandbox docker --sandbox-image bale-eval:local \
  --artifacts-dir "$WORK/structural" \
  --json "$WORK/structural.json" \
  --output "$WORK/structural.md"
```

预期：`passed 0/20 (failed 20, errors 0)`、**退出码 1**（有 failed 任务属预期）、
`manifest.oracle_execution=container`、`manifest.hermetic=false`、
`metrics.infrastructure_error_rate=0`。

现场解释口径：本地构建的镜像没有可拉取的 registry digest，所以 `hermetic=false`
是设计行为；`golden 2.0.0` 已移除 8 道送分题，FakeProvider 不读文件、不修代码、
也不会输出明确拒绝，因此 20 题按预期全部失败。`0/20` 证明的是「没有免费通过题
且零基础设施错误」，**不是能力分数、也不是相对旧 `8/20` 的退步**。完整说明见
[评测状态与已知限制](evaluation/STATUS.md)，已核验产物见
[结构回归证据](evaluation/evidence/2026-12-10-structural-docker/README.md)。

## 5. 交付前自检

```bash
ruff check src tests
ruff format --check src tests
pytest -q                      # 648 passed / 7 skipped（655 collected）
python -m compileall examples
```

CI 的 `.github/workflows/ci.yml` 有 `test`、`eval-image`、`structural-regression`
三个 job，可直接把 Actions 页面作为工程规范性的证据。

## 6. 这段演示能证明 / 不能证明

| 能证明 | 不能证明 |
|---|---|
| 运行时各模块是真代码、彼此连通 | 某个模型解决编程任务的能力 |
| 审批、幂等、超时、错误归一化、快照与撤销按契约工作 | 评测分数或改进结论 |
| 证据（Session/Trace/报告/diff）可生成且可读 | 跨机器逐字节复现（除非用 CI 的可拉取 digest） |
| 离线路径稳定、无需密钥、适合复现 | 抗注入能力（安全违规率结构性恒为 0） |

不要把演示说成「Agent 自己改好了代码」：第 3 步的工具调用是**脚本化**的，
第 2 步根本没发生工具调用。诚实说明边界反而更能体现对系统的掌控。

## 7. 清理

```bash
rm -rf "$WORK"
```

## 相关文档

- [README · 能证明什么](../README.md)
- [评测状态与已知限制](evaluation/STATUS.md)（含常见追问速答）
- [评测指南](evaluation/README.md)
- [快速启动](quickstart.md)、[配置参考](configuration.md)
