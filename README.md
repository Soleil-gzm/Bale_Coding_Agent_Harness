# Bale Coding Agent Harness

> 一个**受治理（governed）**的编码 Agent 运行时：内置 ReAct 循环、统一工具注册表、工作区安全边界、沙箱执行、会话持久化，以及一套可复现的评估体系，同时提供 CLI 与 HTTP 两种接入方式。

[![CI](https://github.com/Soleil-gzm/Bale_Coding_Agent_Harness/actions/workflows/ci.yml/badge.svg)](https://github.com/Soleil-gzm/Bale_Coding_Agent_Harness/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue)
![License](https://img.shields.io/badge/license-MIT-green)

- **包名**：`bale-harness` ｜ **命令行**：`bale` ｜ **许可证**：MIT
- **仓库**：<https://github.com/Soleil-gzm/Bale_Coding_Agent_Harness>

---

## 它解决什么问题

让一个 LLM 编码 Agent 在**不越权、不失控、可复现**的前提下完成真实代码任务：

- ReAct 执行循环 + 统一工具注册表（校验 / 审批 / 超时 / 错误归一化）
- 工作区路径防护、写操作审批、影子 Git 检查点与一键回滚
- 迭代 / Token / 费用 / 墙钟 四重预算
- SQLite 会话持久化与中断恢复
- `local` / 无网络 `docker` 两种沙箱
- BM25 + 向量混合代码检索
- 黄金题集 + 预飞行校验 + 容器验收 + 确定性结构回归

## 30 秒上手

```bash
git clone https://github.com/Soleil-gzm/Bale_Coding_Agent_Harness.git
cd Bale_Coding_Agent_Harness
python -m pip install -e ".[dev]"

# 配置模型（OpenAI 兼容）
export BALE_PROVIDER=openai
export BALE_OPENAI_API_KEY=sk-...

# 跑一轮编码任务
bale run --workspace ./workspace --message "把 greetings.py 改成 hello" --yes --sandbox local

# 或进入交互式会话
bale chat --workspace ./workspace --yes
```

不配置模型也能离线体验：默认 `provider=fake`，见 [examples/demo/scripted_run.py](examples/demo/scripted_run.py)。

## 文档

完整文档统一存放于 [`docs/`](docs/README.md)：

| 文档 | 内容 |
| --- | --- |
| [docs/README.md](docs/README.md) | 项目主页：定位、能力、快速上手、CLI 速查 |
| [docs/architecture.md](docs/architecture.md) | 架构设计：分层、执行循环、工具网关、安全与检查点、检索 |
| [docs/evaluation.md](docs/evaluation.md) | 评估体系：题集格式、黄金验证、沙箱验收、报告产物 |
| [docs/http-api.md](docs/http-api.md) | HTTP 服务：路由、鉴权、审批、SSE 流、会话与取消 |

## 开发

```bash
pytest -q
ruff check src tests
ruff format --check src tests
```

CI（[.github/workflows/ci.yml](.github/workflows/ci.yml)）执行 lint、pytest，并在 Docker 中连续两次运行黄金题集做**确定性结构回归**。

## 开源协议

基于 [MIT License](LICENSE) 开源。
