# mini-bale

它默认用一个**假模型**（`FakeModelClient`），不用 API key、不联网，第一次运行就能看清控制流程：模型先要一次 `read_file`，拿到工具结果后给出最终答案。

## 跑起来

在仓库根目录：

```bash
cd examples/mini-bale
```

```bash
uv run python -m mini_bale --cwd ../.. "what is this repo"
```

输出一句最终答案。运行工件写在工作区的 `.mini-bale/runs/<run_id>/` 下：`task_state.json`、`trace.jsonl`、`report.json`，和完整 Bale 的格式一个思路。

跑测试：

```bash
uv run pytest -q
```

## 按什么顺序读

| 顺序 | 文件 | 行数 | 读的时候想清楚 |
|---|---|---|---|
| 1 | [`mini_bale/agent_loop.py`](mini_bale/agent_loop.py) | 76 | 一步里发生了什么：拼 prompt、调模型、解析、执行工具、记 trace；什么时候停 |
| 2 | [`mini_bale/runtime.py`](mini_bale/runtime.py) | 69 | 模型回复怎么被解析成 `tool`、`retry`、`final` 三种结果 |
| 3 | [`mini_bale/context_manager.py`](mini_bale/context_manager.py) | 45 | prompt 由哪几段组成；历史只留最近 12 条 |
| 4 | [`mini_bale/tools.py`](mini_bale/tools.py) | 153 | 五个工具；哪些算 risky；路径怎么限制在工作区里 |
| 5 | [`mini_bale/tool_executor.py`](mini_bale/tool_executor.py) | 64 | 校验、审批、执行的顺序 |
| 6 | [`mini_bale/state.py`](mini_bale/state.py) | 92 | 一次运行的状态和工件怎么落盘 |
| 7 | [`mini_bale/workspace.py`](mini_bale/workspace.py)、[`providers.py`](mini_bale/providers.py)、[`cli.py`](mini_bale/cli.py) | 116 | 工作区快照、假模型、命令行入口 |

## 和完整 Bale 的对应

每个文件在完整版里都有同名或同职责的位置，[`tests/test_contract.py`](tests/test_contract.py) 会检查这些路径都存在：

| mini-bale | 完整 Bale | 完整版多了什么 |
|---|---|---|
| `agent_loop.py` | [`bale/agent_loop.py`](../../bale/agent_loop.py) | 中断记录、格式错误归因、实时进度事件 |
| `runtime.py` | [`bale/runtime.py`](../../bale/runtime.py) | 原生 tool calling、`delegate` 只读子 agent、session 和 checkpoint |
| `context_manager.py` | [`bale/context_manager.py`](../../bale/context_manager.py) | 分段预算、历史压缩、工作记忆、稳定前缀 |
| `providers.py` | [`bale/providers/clients.py`](../../bale/providers/clients.py) | DeepSeek、OpenAI 兼容、Anthropic 兼容、Ollama 四种真实后端 |
| `tools.py` | [`bale/tools.py`](../../bale/tools.py) | `run_shell` 三级判定、MCP 工具、`tool_search`、skill |
| `tool_executor.py` | [`bale/tool_executor.py`](../../bale/tool_executor.py) | 交互式审批和超时、重复调用拦截、工作区快照 |
| `state.py` | [`bale/task_state.py`](../../bale/task_state.py)、[`bale/run_store.py`](../../bale/run_store.py) | prompt 和输出按 hash 存 blob，`bale replay` 离线复核 |
| `workspace.py` | [`bale/workspace.py`](../../bale/workspace.py) | git 信息、工作区指纹、快照缓存 |
| `cli.py` | [`bale/cli.py`](../../bale/cli.py) | 启动横幅、REPL 命令、`--resume`、provider 配置 |

mini-bale 里完全没有的：真实模型、`run_shell`、交互式审批（只有 `auto` 和 `never`）、记忆、断点续跑、MCP、评测和回放。这些按完整 Bale 的 [README](../../README.md#从-600-行读起) 里的顺序往下读。

## 换成真实模型

`complete(prompt, max_new_tokens)` 返回一段文本，这就是模型客户端的全部接口。把 [`cli.py`](mini_bale/cli.py) 里的 `FakeModelClient()` 换成任何实现了这个方法的对象，比如完整 Bale 的 [`bale/providers/clients.py`](../../bale/providers/clients.py) 里的客户端，mini-bale 就会调真实模型。假模型也可以传入一串固定回复（`FakeModelClient(outputs=[...])`），测试里就是这么用的。
