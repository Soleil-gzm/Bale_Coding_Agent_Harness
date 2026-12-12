# 架构设计

本文说明 Bale Harness 的分层结构、执行路径与关键治理机制。代码对应实现均位于 `src/bale_harness/`。

---

## 分层概览

```
┌────────────────────────────────────────────────────────────┐
│  接入层    CLI (cli.py)        HTTP (http.py)                │
├────────────────────────────────────────────────────────────┤
│  领域层    Turn / TurnRequest / RunResult（pydantic 契约）    │
├────────────────────────────────────────────────────────────┤
│  执行核心  AgentLoop (agent/loop.py)                        │
│            ├─ ContextBuilder（上下文裁剪）                   │
│            ├─ ToolRegistry（工具网关）                       │
│            ├─ ShadowGit（影子检查点）                        │
│            ├─ SessionStore（SQLite 会话）                    │
│            └─ TraceExporter（JSONL 追踪）                    │
├────────────────────────────────────────────────────────────┤
│  能力层    Tools（read/write/exec/git/code_search/mcp/...）   │
│            Sandbox（local / docker）  WorkspaceGuard         │
│            RepoIndex（BM25+向量混合检索）                    │
├────────────────────────────────────────────────────────────┤
│  模型层    providers.py（fake / openai 兼容）                │
└────────────────────────────────────────────────────────────┘
```

各层单向依赖：接入层 → 执行核心 → 能力层 / 模型层；领域契约贯穿全局。

---

## ReAct 执行循环

核心实现在 [agent/loop.py](../src/bale_harness/agent/loop.py) 的 `AgentLoop`。

一个 Turn 的驱动过程：

1. **上下文组装**：`ContextBuilder` 把系统前缀（含检索注入的工作区摘录）、历史消息、当前消息组装进上下文，并按 `context_window` 裁剪。
2. **模型调用**：通过 `ModelProvider` 发起一次 chat completion。
3. **工具分发**：若模型返回工具调用，逐个交由 `ToolRegistry` 执行；若返回最终文本则结束。
4. **预算判断**：每轮检查迭代次数、Token、费用、墙钟时间是否触顶，触顶即终止。
5. **循环**：把工具结果回填消息历史，回到第 2 步。

循环在以下任一条件下终止：

- 模型返回最终答案（无工具调用）；
- `finish` 工具被成功调用；
- 致命错误、迭代预算、Token/费用/时间预算触达；
- 收到取消请求（HTTP `/cancel` 或中断）。

---

## 工具注册表（ToolRegistry）

所有工具调用统一经过 [agent/tools/registry.py](../src/bale_harness/agent/tools/registry.py)，在执行前统一施加：

- **参数校验**：JSON Schema 级别的入参校验；
- **审批**：写 / 执行类调用按 `ApprovalMode` 决定是否需要 `Decider`；
- **超时**：每个工具自带 `timeout_ms`；
- **错误归一化**：异常被捕获并转成结构化 `ToolResult`，避免单次失败打穿循环；
- **并发安全标记**：只读工具可并发，写工具串行。

内置工具集（见 [agent/tools/](../src/bale_harness/agent/tools/)）：

| 类别 | 工具 |
| --- | --- |
| 只读 | `read_file`、`list_files`、`search_files`、`search_code` |
| 写入 | `write_file`、`edit_file`、`move_file`、`delete_file`、`apply_patch` |
| 执行 | `shell`、`run_tests` |
| 会话 | `git_diff`、`finish` |
| 扩展 | MCP stdio servers、`search_knowledge`（外部知识库） |

---

## 安全边界与审批

- **WorkspaceGuard**（[agent/security.py](../src/bale_harness/agent/security.py)）：所有路径在解析前先校验是否落在工作区内，逃逸路径直接拒绝。
- **ApprovalMode**：
  - `approve_write`：写入与命令执行需审批（默认）；
  - 其余模式由 `Decider`（交互式确认 / `auto_approve`）决定。
- **HTTP 下的异步审批**：副作用调用会挂起并生成 `approval_requested` 事件，由外部调用方通过 `/v1/runs/{id}/approvals/...` 批准或拒绝，超时默认拒绝（fail-safe）。

---

## 影子 Git 检查点（ShadowGit）

[agent/checkpoint.py](../src/bale_harness/agent/checkpoint.py) 在工作区**之外**维护一个私有 git 仓库：

- 每个迭代自动快照一次；
- 结束时产出累计 diff，随 `RunResult` 返回；
- 可通过 `bale undo` 或 `bale checkpoint list/clean` 查看与回滚；
- 检查点目录强制位于工作区之外，避免把快照写进被治理的代码库。

---

## 会话与可恢复性

[agent/session.py](../src/bale_harness/agent/session.py) 基于 SQLite 持久化：

- 消息、Turn 状态、已执行工具调用、轮后记忆；
- 中断的 Turn 可通过 `--resume` 恢复，且不会重复副作用；
- `bale report` 可把任意会话渲染成 Markdown 报告。

---

## 沙箱执行

[agent/sandbox.py](../src/bale_harness/agent/sandbox.py) 提供两种后端：

| 后端 | 行为 |
| --- | --- |
| `local` | 直接在宿主执行（非密封，需显式 `--allow-local`） |
| `docker` | 每次命令新起容器、默认禁网、限制内存/CPU/PID、非 root 用户 |

评估场景下，验收（oracle）命令也在独立容器中执行，避免与 Agent 工作区互相污染。

---

## 代码检索（RepoIndex）

[repo_index/](../src/bale_harness/repo_index/) 提供 **BM25 词法 + 向量语义** 的混合索引：

- 对工作区分块建索引，按 `retrieval_alpha` 加权融合两路分数；
- 可注入 Embedding 模型（`embedding_model` / `embedding_base_url`）；
- 每个 Turn 开始时把检索到的相关摘录作为**不可信工作区上下文**注入系统前缀。

---

## 配置体系

[settings.py](../src/bale_harness/settings.py) 基于 `pydantic-settings`，所有配置项均带 `BALE_` 前缀并支持 `.env` 文件。关键分组：

- 模型：`BALE_PROVIDER` / `BALE_OPENAI_*`；
- 预算：`BALE_CONTEXT_WINDOW`、费用费率；
- 沙箱：`BALE_SANDBOX_BACKEND` / `BALE_SANDBOX_IMAGE` / 资源限额；
- 检索：`BALE_RETRIEVAL_*`、Embedding；
- HTTP：`BALE_HTTP_API_KEY(S)`、限流、审批、审计日志。

---

## 设计原则小结

1. **Fail-safe 默认**：未配置审批者时，写/执行一律拒绝；未配置模型时仅允许 `fake`。
2. **治理优先于便利**：任何有副作用的动作都可审计、可回滚、可限流。
3. **可复现**：评估、沙箱镜像、依赖锁、确定性结构回归共同保证结果可复现。
4. **分层可替换**：模型供应商、工具、沙箱、检索均可插拔，核心循环不依赖具体实现。
