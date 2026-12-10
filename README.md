# Bale Coding Agent Harness

Bale Coding Agent Harness 是一个面向 Coding Agent 的运行时薄内核：把模型交互、工具治理、上下文管理、隔离执行、状态恢复和执行证据组织成一套可审计的工程闭环。

## 亮点

- **薄内核**：ReAct 循环 + `ToolRegistry` 统一治理（参数校验 / 审批 / 幂等 / 超时 / 错误归一），所有工具过同一道闸。
- **双入口共享同一 Runtime**：`bale run` / `bale chat` CLI 与 `POST /v1/runs` + SSE 流式推送复用同一 `build_turn` / `AgentLoop`，行为一致。
- **可恢复**：SQLite Session 持久化 + ShadowGit 逐迭代快照，支持 `bale undo` 与中断后 `--resume`（已提交的写操作不重复执行）。
- **可隔离**：Local / Docker 双沙箱，Docker 模式每条命令独立容器、无网络、只读根文件系统。
- **可评测**：内置固定任务 harness `bale eval`（20 题 golden suite，F2P/P2P/hidden 判定），CI 以 FakeProvider 做结构回归硬断言。
- **可观测**：JSONL Trace span 树（脱敏）、Markdown 运行报告、可选成本估算。

无需 API Key 即可体验的离线演示路径见[离线演示](docs/demo.md)。

## 文档导航

| 我想… | 读这个 |
|---|---|
| 5 分钟跑起来 | [快速启动](docs/quickstart.md) |
| 了解架构与模块契约 | [架构设计](docs/architecture.md) |
| 配环境变量 / Provider | [配置参考](docs/configuration.md) |
| Docker 部署 HTTP 服务 | [Docker 部署](docs/deployment.md) |
| 搞清信任边界 | [安全模型](docs/security.md) |
| 跑评测 / 看任务格式 | [评测指南](docs/evaluation/README.md) |
| 排错 | [问题排查](docs/troubleshooting.md) |

完整索引见 [文档索引](docs/README.md)。

## 快速开始

```bash
# 安装（Python 3.11+）
python -m venv .venv && source .venv/bin/activate
python -m pip install --require-hashes -r requirements.lock
python -m pip install --no-deps .

# 离线跑一个 ReAct 循环（FakeProvider，无需模型 Key）
bale run --message "Inspect the repository" --workspace "$PWD" --yes

# 接真实模型（本地 Ollama 或 DeepSeek）
export BALE_PROVIDER=openai
export BALE_OPENAI_BASE_URL=http://127.0.0.1:11434/v1
export BALE_OPENAI_MODEL=qwen3:8b
bale run --message "Inspect the repository" --workspace "$PWD" --yes

# 启动 HTTP 服务（SSE 流式）
uvicorn bale_harness.http:create_app --factory
```

更多命令（Session 恢复、`bale chat` 多轮、`bale eval`、MCP）见[快速启动指南](docs/quickstart.md)。

## 技术栈

Python 3.11 · Pydantic v2 · Typer / FastAPI · 标准库 `urllib`（无额外 HTTP 依赖）· SQLite（标准库 `sqlite3`）· 仅标准库 BM25 检索（可选 OpenAI 兼容向量混合）· MCP（stdio / HTTP / SSE）。测试用 pytest，静态检查用 Ruff。

## 许可证

[MIT License](LICENSE)。
