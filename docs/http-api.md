# HTTP 服务与 API

Bale Harness 除 CLI 外，还提供一套 FastAPI 服务，把 Agent 执行能力暴露为 HTTP 接口，便于嵌入到产品或平台中。实现见 [http.py](../src/bale_harness/http.py)。

---

## 启动

本地直接起：

```bash
uvicorn bale_harness.http:create_app --factory --host 127.0.0.1 --port 8000
```

或用 Docker Compose（见 [compose.yaml](../compose.yaml)）：

```bash
docker compose up
```

服务默认监听 `8000`，容器内已配置 `/health` 健康检查。

---

## 路由总览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查（公开，无需鉴权） |
| POST | `/v1/turns` | 仅构造一个 Turn 请求（不执行） |
| POST | `/v1/runs` | 执行一轮 run，返回最终 `RunResult` |
| POST | `/v1/runs/stream` | 执行 run 并以 SSE 流式返回 trace 事件，末尾为 `result` 事件 |
| GET | `/v1/runs/{run_id}` | 查询 run 当前状态 / 完成后的结果 |
| POST | `/v1/runs/{run_id}/cancel` | 在下一个迭代边界协作式取消 |
| GET | `/v1/runs/{run_id}/report` | 渲染该 run 的会话为 Markdown（需配置 session db） |
| GET | `/v1/runs/{run_id}/approvals` | 列出待处理的审批请求 |
| POST | `/v1/runs/{run_id}/approvals/{approval_id}` | 批准 / 拒绝某次副作用调用 |

除 `/health` 外，配置了 `BALE_HTTP_API_KEY` 或 `BALE_HTTP_API_KEYS` 后，所有 `/v1` 路由都需要 `Authorization: Bearer <token>`。

---

## 鉴权与治理

- **API Key**：`BALE_HTTP_API_KEY`（单一）或 `BALE_HTTP_API_KEYS`（多身份，可按 `read` / `write` scope 细分）。
- **限流**：`BALE_HTTP_RATE_LIMIT_PER_MINUTE` 按调用方限流。
- **审计日志**：`BALE_HTTP_AUDIT_LOG` 落盘请求审计。
- **非交互默认**：HTTP 下写 / 执行工具默认**拒绝**，除非调用方显式设置 `approve_writes=true` 或通过审批接口放行。

---

## 审批流（Approvals）

当 `BALE_HTTP_APPROVALS=true` 时：

1. Agent 发起有副作用的工具调用（写文件 / 执行命令）；
2. 调用被挂起，产生 `approval_requested` trace 事件；
3. 调用方通过 `GET /v1/runs/{id}/approvals` 看到待批请求；
4. 通过 `POST /v1/runs/{id}/approvals/{approval_id}` 批准或拒绝；
5. 超时（`BALE_HTTP_APPROVAL_TIMEOUT_SECONDS`，默认 120s）默认拒绝。

SSE 消费方可监听 `approval_requested` 事件实时响应，无需轮询。

---

## 会话与 MCP

- **会话**：设置 `BALE_HTTP_SESSION_DB` 后，run 持久化到 SQLite；同一 `session_id` 的多次调用共享上下文，但两个并发 run 不能共用同一 session。
- **MCP**：设置 `BALE_MCP_CONFIG` 指向 stdio MCP server 描述文件，服务启动时连接并在每个 run 上注册其工具。

---

## 最小调用示例

```bash
# 1) 健康检查
curl http://127.0.0.1:8000/health

# 2) 执行一轮 run
curl -X POST http://127.0.0.1:8000/v1/runs \
  -H "Authorization: Bearer $BALE_HTTP_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "message": "把 greetings.py 的问候语改成 hello",
    "workspace": "/workspace",
    "token_budget": 128000,
    "approve_writes": true
  }'
```
