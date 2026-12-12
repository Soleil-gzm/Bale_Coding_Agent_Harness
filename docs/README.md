# Bale Coding Agent Harness

> 一个**受治理（governed）**的编码 Agent 运行时：内置 ReAct 循环、统一工具注册表、工作区安全边界、沙箱执行、会话持久化与可复现的评估体系，并同时提供 CLI、HTTP 两种接入方式。

- **包名**：`bale-harness`（`src/bale_harness`），命令行入口为 `bale`
- **Python**：>= 3.11
- **许可证**：MIT
- **仓库**：<https://github.com/Soleil-gzm/Bale_Coding_Agent_Harness>

---

## 项目定位

Bale Harness 解决的核心问题是：**让一个 LLM 编码 Agent 在“不越权、不失控、可复现”的前提下完成真实代码任务**。它不是一个聊天壳，而是一套围绕 Agent 执行的治理基础设施：

| 能力 | 说明 |
| --- | --- |
| ReAct 执行循环 | 模型 ↔ 工具多轮驱动，直到产出最终答案或触达预算上限 |
| 工具注册表 | 每次工具调用统一经过参数校验、审批、超时与错误归一化 |
| 工作区防护 | `WorkspaceGuard` 拒绝任何逃逸出工作区的读写路径 |
| 审批策略 | 交互式确认 / 自动批准 / HTTP 异步审批三种模式 |
| 预算控制 | 迭代次数、Token、费用、墙钟时间四重预算 |
| 影子 Git 检查点 | 每次迭代在独立 git 目录快照工作区，支持一键回滚 |
| 会话持久化 | SQLite 持久化消息、工具调用与记忆，中断后可恢复 |
| 沙箱执行 | `local` 与无网络 `docker` 两种后端 |
| 代码检索 | BM25 + 向量混合索引，按工作区语义检索 |
| 可复现评估 | 黄金题集、预飞行数据校验、容器验收、确定性回归 |

---

## 核心概念一览

```
用户消息 (Turn)
      │
      ▼
┌──────────────── AgentLoop ────────────────┐
│  上下文组装 → 模型调用 → 工具分发 → 执行结果  │
│     ↑                          │            │
│     └────── 预算/中断循环 ◄─────┘            │
└────────────────────────────────────────────┘
      │                        │
      ▼                        ▼
 RunResult（答案/差异/用量）   ShadowGit 快照 + SessionStore 落库
```

- **Turn**：一次用户消息驱动的完整执行单元。
- **RunResult**：本轮最终结果（状态、答案、迭代数、工具调用数、Token 用量、估算费用、工作区 diff）。
- **ToolRegistry**：所有工具（读、写、执行、git、MCP、知识库）的统一网关。

---

## 快速上手

### 1. 环境准备

```powershell
git clone https://github.com/Soleil-gzm/Bale_Coding_Agent_Harness.git
cd Bale_Coding_Agent_Harness

python -m venv .venv
.venv\Scripts\Activate.ps1

python -m pip install -e ".[dev]"
```

### 2. 配置模型

所有配置通过 `BALE_` 前缀环境变量（或 `.env` 文件）注入：

```bash
# 使用 OpenAI 兼容接口（含本地 Ollama 等）
export BALE_PROVIDER=openai
export BALE_OPENAI_API_KEY=sk-...
export BALE_OPENAI_BASE_URL=https://api.openai.com/v1   # 或你的兼容网关
export BALE_OPENAI_MODEL=gpt-4o-mini
```

> 不配置模型也可以直接体验：默认 `provider=fake`（脚本化响应），离线演示见
> [examples/demo/scripted_run.py](../examples/demo/scripted_run.py)。

### 3. 跑一轮编码任务

```bash
# 非交互执行：让 Agent 修改某个工作区
bale run --workspace ./workspace \
  --message "把 greetings.py 的问候语改成 hello" \
  --yes --sandbox local

# 或进入交互式多轮会话
bale chat --workspace ./workspace --yes
```

> 注：`--allow-local` 仅在 `bale eval` 使用 `local` 沙箱时为显式必需项（评估默认要求密封），
> 日常 `run` / `chat` 默认即为 local 后端，无需该参数。

### 4. 运行测试与 Lint

```bash
pytest -q
ruff check src tests
ruff format --check src tests
```

---

## CLI 命令速查

| 命令 | 作用 |
| --- | --- |
| `bale run` | 对工作区执行一轮 ReAct run |
| `bale chat` | 交互式多轮会话（`/exit` 退出） |
| `bale turn` | 仅构造一个 Turn 请求（JSON），不执行 |
| `bale search` | 对工作区做 BM25/向量代码检索 |
| `bale eval` | 运行评估任务集（详见评估文档） |
| `bale report` | 为已持久化的会话渲染 Markdown 报告 |
| `bale session list/show` | 查看已持久化会话 |
| `bale trace` | 汇总 JSONL trace 文件 |
| `bale undo` | 从影子 Git 检查点恢复工作区 |
| `bale checkpoint list/clean` | 管理快照 |

完整参数请用 `bale <command> --help` 查看。

---

## 项目结构

```
Bale_Coding_Agent_Harness/
├── src/bale_harness/
│   ├── agent/            # ReAct 循环、审批、检查点、会话、沙箱、安全、工具
│   ├── eval/             # 评估 runner、oracle、证据、manifest、报告
│   ├── repo_index/       # 混合索引与检索
│   ├── cli.py            # typer CLI
│   ├── http.py           # FastAPI 服务
│   ├── providers*.py     # 模型供应商（fake / openai）
│   └── settings.py       # pydantic-settings 配置
├── examples/
│   ├── demo/             # 离线脚本化演示
│   ├── eval/             # 评估题集（tasks.json + golden suite）
│   └── mcp/              # MCP server 示例
├── docker/               # 评估专用镜像（无网络、固定 Python/pytest）
├── tests/                # 全量 pytest 测试
└── docs/                 # 本目录
```

---

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [architecture.md](./architecture.md) | 架构设计：分层、执行循环、工具网关、安全与检查点、检索 |
| [evaluation.md](./evaluation.md) | 评估体系：题集格式、黄金验证、沙箱与验收、报告产物 |
| [http-api.md](./http-api.md) | HTTP 服务：路由、鉴权、审批、SSE 流、会话与取消 |

---

## 开发与 CI

- 依赖锁定于 [requirements.lock](../requirements.lock)，CI 用 `--require-hashes` 安装。
- GitHub Actions（[.github/workflows/ci.yml](../.github/workflows/ci.yml)）执行：lint → pytest → 在 Docker 中跑两次 golden suite 做**确定性结构回归**。
- 提交信息遵循小步提交、语义化英文格式。

---

## 开源协议

本项目基于 [MIT License](../LICENSE) 开源。
