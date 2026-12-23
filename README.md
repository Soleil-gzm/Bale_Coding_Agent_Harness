# Bale

一个跑在本地的仓库级 coding agent harness：把模型放进一个有边界、可审计的控制循环里，而不是把整个仓库和 shell 直接交给模型。

![Bale 启动界面](assets/screenshots/bale-start.png)

## 它是什么

Bale 包在模型外面的是一套工程约束，而不是一个聊天壳：

- **工具是显式白名单**：读、搜、写、改、跑命令、只读子 agent，模型只能在这组动作里选择。
- **每次运行都留痕**：`task_state.json`、`trace.jsonl`、`report.json` 加内容寻址的 prompt/output blob，事后可以离线复核。
- **模型后端可替换**：DeepSeek、OpenAI-compatible、Anthropic-compatible、本地 Ollama，同一套 runtime，只换 client。
- **上下文有预算**：稳定前缀 + 工作记忆 + 相关记忆 + 历史分段分配，超预算时按优先级压缩，而不是截断最后一句。

## 核心能力

| 能力 | 实现位置 | 说明 |
| --- | --- | --- |
| 控制循环 | `bale/agent_loop.py` | 组 prompt、调模型、解析、执行工具、写 trace，并给出停止原因 |
| 工具注册与校验 | `bale/tools.py` | 6 个内置工具 + `delegate`，简写 schema 自动翻译成 JSON Schema |
| 执行治理 | `bale/tool_executor.py` | 参数校验、重复调用拦截、风险工具审批、执行前工作区快照 |
| 上下文预算 | `bale/context_manager.py` | 分段预算与压缩顺序，稳定前缀可命中 provider 的 prompt cache |
| 记忆 | `bale/features/memory.py` | 分层工作记忆，按当前请求检索相关条目 |
| Skill | `bale/features/skills.py` | `.bale/skills/<name>/SKILL.md` 渐进加载，prefix 里只常驻一行目录 |
| 会话与续跑 | `bale/session_store.py`、`bale/checkpoint.py` | 原子写的 JSON session，`--resume latest`，checkpoint 保留最近 8 个 |
| 运行工件与回放 | `bale/run_store.py`、`bale/replay.py` | blob 按 hash 存储，`bale replay` 只读工件即可复核解析与报告一致性 |
| MCP 接入 | `bale/mcp.py` | stdio JSON-RPC，外部工具命名 `mcp__<server>__<tool>`，与内置工具走同一道闸口 |
| 工具检索 | `bale/tool_search.py` | `--tool-loading deferred` 时外部工具按关键词检索后才可见 |
| 安全与脱敏 | `bale/security.py`、`bale/gitsafe.py` | 敏感环境变量脱敏、git 查询禁用 hooks/filter、危险命令拦截 |
| 评测 | `bale/evaluation/` | 确定性契约基准、真实模型评测、失败归因与成本统计 |

## 快速开始

要求 Python >= 3.10，无强制运行时依赖。

```bash
conda activate bale-env
pip install -e .
cp .env.example .env
```

在 `.env` 里只填你要用的 provider key，推荐默认路径是 DeepSeek：

```bash
BALE_DEEPSEEK_API_KEY="your-api-key"
```

然后直接启动交互模式：

```bash
bale
```

也可以用 `uv` 运行，无需安装：

```bash
uv run bale
```

启动后是一个 REPL，支持 `/help`、`/memory`、`/session`、`/reset`、`/exit`。

![Bale REPL](assets/screenshots/bale-repl.png)

## 常用用法

一次性任务：

```bash
bale "把 benchmarks/fixtures/off_by_one/ranges.py 里的边界错误修掉，并跑测试"
```

指定工作区与限制步数：

```bash
bale --cwd path/to/repo --max-steps 10 "定位 CI 日志里的失败原因"
```

恢复上一次会话：

```bash
bale --resume latest
```

切换模型后端：

```bash
bale --provider openai --model gpt-5.4
bale --provider anthropic --model claude-sonnet-4-6
bale --provider ollama --model qwen3.5:4b
```

风险工具默认逐次审批，也可以整体放开或全部拒绝：

```bash
bale --approval auto "给 ranges.py 补一个测试"    # 不打断
bale --approval never "只读分析这个仓库"           # 拒绝所有风险工具
bale --approval-timeout 30 "更新文档"              # 超时按拒绝处理
```

工具调用协议二选一：

```bash
bale --tool-protocol text     # 默认：模型输出 <tool>{json}</tool>，任何模型可用
bale --tool-protocol native   # provider 原生 tool calling，不支持时自动退回 text
```

接入 MCP server，并把外部工具放进按需检索模式：

```bash
bale --mcp-config mcp.json --tool-loading deferred "查一下内部知识库"
```

`mcp.json` 使用常见格式：

```json
{
  "mcpServers": {
    "docs": {"command": "python", "args": ["server.py"], "env": {"TOKEN": "..."}}
  }
}
```

MCP 配置必须显式传入，打开陌生仓库不会自动启动任何子进程。

复盘一次运行：

```bash
bale replay <run_id>
bale replay <run_id> --step 2    # 打印第 2 次模型调用的 prompt 与原始输出
```

## 运行流程

1. 构建工作区上下文与稳定 prompt 前缀。
2. 把用户请求写入 session 历史。
3. 为本次运行创建 task state。
4. 按预算组装 prompt。
5. 请求模型。
6. 把回复解析为工具调用、格式重试或最终答案。
7. 经运行时策略校验并执行工具。
8. 写入 task state、trace、checkpoint 与 report。

详细说明见 [`docs/architecture/agent-harness-v1-overview.md`](docs/architecture/agent-harness-v1-overview.md)。

## 运行工件

每次运行都会在 `.bale/runs/<run_id>/` 下留下完整证据：

```text
.bale/runs/<run_id>/
├── task_state.json   # 尝试次数、工具步骤、状态、停止原因、最终答案
├── trace.jsonl       # prompt / model / tool / checkpoint / finish 事件时间线
├── report.json       # 复核摘要、prompt 元数据、记忆变更、执行元数据
└── blobs/<sha256>.txt  # 模型实际看到的 prompt 与原始输出
```

trace 里只记 blob 的 hash，相同内容只存一份。因此 `bale replay` 可以在不调模型的情况下校验内容完整性、用当前解析器重放每一步，并核对 report 字段。

## 目录结构

```text
bale/                 # agent 包：runtime、工具、上下文、存储、评测
benchmarks/           # 三套任务集与 fixture 仓库
tests/                # 运行时契约、工具、安全、评测、CLI 测试
examples/mini-bale/   # 约 600 行的最小实现，按控制流程顺序阅读
examples/mcp_demo_server.py
scripts/              # 评测、写入量测量、工件索引等脚本
docs/                 # 架构与 provider 配置说明
assets/               # 启动截图与吉祥物素材
```

## 评测

三套任务集职责不同：

| 任务集 | 用途 |
| --- | --- |
| `benchmarks/coding_tasks.json` | 脚本化假模型跑确定性契约，检查 runtime 行为不回归 |
| `benchmarks/real_tasks.json` | 真实模型的常规修 bug、补功能、多文件改动任务 |
| `benchmarks/hard_tasks.json` | 缓存失效、跨文件重命名、金额舍入、CI 日志定位等困难任务 |

真实模型评测从运行工件里计算通过率、格式错误率、token 与缓存命中、失败归因：

```bash
python scripts/run_real_eval.py
python scripts/run_tool_scaling.py
python scripts/run_retention.py
python scripts/run_recovery_and_writes.py
```

所有指标都从 `trace.jsonl` 与 `report.json` 重算，不依赖进程内状态，拿到别人的运行目录也能复现。

## 测试

```bash
conda run -n bale-env python -m pytest -q
```

覆盖控制循环、工具执行与审批、上下文预算、记忆、checkpoint 与续跑、MCP 与工具检索、原生工具协议、安全不变量、评测与回放，以及 `examples/mini-bale` 的契约测试。

## 配置

Provider 优先级为 `--provider > BALE_PROVIDER > deepseek`，key 只从环境变量读取：

| provider | 默认接口 | 关键变量 |
| --- | --- | --- |
| `deepseek` | `https://api.deepseek.com/anthropic` | `BALE_DEEPSEEK_API_KEY` |
| `openai` | `https://www.right.codes/codex/v1` | `BALE_OPENAI_API_KEY` 或 `BALE_RIGHT_CODES_API_KEY` |
| `anthropic` | `https://www.right.codes/claude/v1` | `BALE_ANTHROPIC_API_KEY` 或 `BALE_RIGHT_CODES_API_KEY` |
| `ollama` | `http://127.0.0.1:11434` | 不需要 |

完整变量、回退顺序与示例见 [`docs/providers.md`](docs/providers.md)。

## 延伸阅读

- [`docs/architecture/agent-harness-v1-overview.md`](docs/architecture/agent-harness-v1-overview.md)：运行时结构与工件定义
- [`examples/mini-bale/README.md`](examples/mini-bale/README.md)：按 76 行一步的顺序读控制循环
- [`docs/review-pack/README.md`](docs/review-pack/README.md)：项目定位、架构地图与评审入口
