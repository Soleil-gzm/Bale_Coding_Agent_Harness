# 模型后端配置


Bale 启动时会读取项目根目录的 `.env`。本地真实 key 放在 `.env`，仓库只保留 `.env.example`。配置优先级是：

```text
显式 CLI 参数 > .env 里的 BALE_* 变量 > 旧环境变量 > 代码默认值
```

Provider 选择的具体顺序是：

```text
--provider > BALE_PROVIDER > 代码默认 deepseek
```

不传 `--provider` 且没有 `BALE_PROVIDER` 时默认使用 `deepseek`。这是推荐配置路径：DeepSeek 的 Anthropic-compatible endpoint 比本地 Ollama 更少依赖本机模型环境，也比 OpenAI-compatible/Anthropic-compatible 代理少一层默认 gateway 假设。其他 provider 仍然保留，可以在 `.env` 里写 `BALE_PROVIDER=openai`、`BALE_PROVIDER=anthropic`、`BALE_PROVIDER=ollama`，也可以显式传 `--provider openai`、`--provider anthropic` 或 `--provider ollama`。

`.env` 会在构建 provider client 前加载，并覆盖当前进程里的同名环境变量。模型名和 base URL 可以通过 `--model`、`--base-url` 临时覆盖；API key 只从环境变量读取。

本地第一次配置：

```bash
cp .env.example .env
```

然后把要使用的 provider key 填进去。`.env` 已经被 `.gitignore` 忽略，不要提交真实 key。

## 推荐配置：DeepSeek

最小配置只需要 key：

```bash
BALE_DEEPSEEK_API_KEY="your-api-key"
```

默认模型和接口是：

```bash
BALE_DEEPSEEK_API_BASE="https://api.deepseek.com/anthropic"
BALE_DEEPSEEK_MODEL="deepseek-flash"
```

所以常规情况下 `.env` 里只填 `BALE_DEEPSEEK_API_KEY` 就能直接启动：

```bash
uv run bale
```

如果你需要临时切模型或代理地址，不必改 `.env`，可以直接覆盖：

```bash
uv run bale --model deepseek-v4-pro --base-url https://api.deepseek.com/anthropic
```

DeepSeek 当前走 Anthropic-compatible Messages API，所以 runtime 里复用的是 Anthropic-compatible client；这只影响 HTTP 协议，不影响 CLI 用法。

工具调用有两种协议，用 `--tool-protocol` 切换：

- `text`（默认）：模型在回复里写 `<tool>{json}</tool>`，由 bale 解析。任何模型都能用。
- `native`：工具定义通过 provider 的 tool calling 接口（Anthropic 的 `tools` / OpenAI Responses 的 `function`）发送，模型返回结构化调用。稳定的 prefix 作为 system 发送，记忆、历史和当前请求放在 user 消息里。provider 不支持时自动退回 `text`；模型无视 tools、仍在文本里写 `<tool>` 标签时，也会按文本协议解析。

两种协议下，每一步都是一条新的单轮请求，历史由 bale 的上下文管理拼进 prompt，不会回传上一轮的 assistant 消息，所以不需要原样回放 thinking block。DeepSeek 请求里仍默认关闭 thinking，原因是思考内容会占用单步输出预算。两种协议的格式错误率可以用真实模型评测对比（见 README 的[评测](../README.md#评测)）。

## 可选配置：right.codes

right.codes 在 Bale 里有两条可选 provider 路径：

- `--provider openai`：走 OpenAI-compatible `/responses`，默认 base URL 是 `https://www.right.codes/codex/v1`，默认模型是 `gpt-5.4`
- `--provider anthropic`：走 Anthropic-compatible `/messages`，默认 base URL 是 `https://www.right.codes/claude/v1`，默认模型是 `claude-sonnet-4-6`

如果 right.codes 给你的是一把共享 key，推荐只填这一项：

```bash
BALE_RIGHT_CODES_API_KEY="your-right-codes-key"
```

然后按需要选择 provider：

```bash
uv run bale --provider openai
uv run bale --provider anthropic
```

如果你想显式区分两条 provider 的 key，也可以分别配置：

```bash
BALE_OPENAI_API_KEY="your-right-codes-key-for-codex"
BALE_ANTHROPIC_API_KEY="your-right-codes-key-for-claude"
```

不要在 `.env` 里写 `BALE_OPENAI_API_KEY=$BALE_RIGHT_CODES_API_KEY` 这种 shell 展开形式；Bale 的 `.env` 解析器只读取字面量，不展开变量引用。要么只写 `BALE_RIGHT_CODES_API_KEY`，要么把 key 字符串分别填到 provider-specific 变量里。

如果请求 right.codes 返回 `API Key额度不足`，说明协议和 endpoint 已经打通，但当前 key 没有可用额度；换一把有额度的 key，或到 right.codes 后台处理额度。

当前 provider 环境变量：

| provider | base URL | API key | model |
| --- | --- | --- | --- |
| `deepseek` | `BALE_DEEPSEEK_API_BASE`，回退 `DEEPSEEK_API_BASE`，默认 `https://api.deepseek.com/anthropic` | `BALE_DEEPSEEK_API_KEY`，回退 `DEEPSEEK_API_KEY` | `BALE_DEEPSEEK_MODEL`，回退 `DEEPSEEK_MODEL`，默认 `deepseek-flash` |
| `openai` | `BALE_OPENAI_API_BASE`，回退 `OPENAI_API_BASE`，默认 `https://www.right.codes/codex/v1` | `BALE_OPENAI_API_KEY`，回退 `OPENAI_API_KEY`、`BALE_RIGHT_CODES_API_KEY`、`RIGHT_CODES_API_KEY`、`BALE_ANTHROPIC_API_KEY`、`ANTHROPIC_API_KEY` | `BALE_OPENAI_MODEL`，回退 `OPENAI_MODEL`，默认 `gpt-5.4` |
| `anthropic` | `BALE_ANTHROPIC_API_BASE`，回退 `ANTHROPIC_API_BASE`，默认 `https://www.right.codes/claude/v1` | `BALE_ANTHROPIC_API_KEY`，回退 `ANTHROPIC_API_KEY`、`BALE_RIGHT_CODES_API_KEY`、`RIGHT_CODES_API_KEY`、`BALE_OPENAI_API_KEY`、`OPENAI_API_KEY` | `BALE_ANTHROPIC_MODEL`，回退 `ANTHROPIC_MODEL`，默认 `claude-sonnet-4-6` |
| `ollama` | `--host`，默认 `http://127.0.0.1:11434` | 不需要 | `--model`，默认 `qwen3.5:4b` |

如果有额外的敏感环境变量需要从 trace/report 里脱敏，可以用 `BALE_SECRET_ENV_NAMES` 配置逗号分隔的变量名，或启动时重复传 `--secret-env-name NAME`。

## OpenAI 兼容接口

如果要改用 OpenAI-compatible `/responses` 服务，显式传 `--provider openai`：

```bash
uv run bale --provider openai
```

默认 OpenAI 兼容接口使用 right.codes 的 Codex endpoint：

```bash
BALE_OPENAI_API_BASE="https://www.right.codes/codex/v1"
BALE_RIGHT_CODES_API_KEY="your-right-codes-key"
BALE_OPENAI_MODEL="gpt-5.4"
```

也可以改成其他 OpenAI-compatible 服务：

```bash
BALE_OPENAI_API_BASE="https://your-api.example/v1"
BALE_OPENAI_API_KEY="your-api-key"
BALE_OPENAI_MODEL="gpt-5.4"
```

## Anthropic 兼容接口

如果要改用 Anthropic-compatible 服务，显式传 `--provider anthropic`：

```bash
uv run bale --provider anthropic
```

默认 Anthropic 兼容接口使用 right.codes 的 Claude endpoint：

```bash
BALE_ANTHROPIC_API_BASE="https://www.right.codes/claude/v1"
BALE_RIGHT_CODES_API_KEY="your-right-codes-key"
BALE_ANTHROPIC_MODEL="claude-sonnet-4-6"
```

如果你的服务端对多个兼容接口复用了同一套密钥，`bale` 也支持从 `BALE_ANTHROPIC_API_KEY` 回退到 `ANTHROPIC_API_KEY`、`BALE_RIGHT_CODES_API_KEY`、`RIGHT_CODES_API_KEY`、`BALE_OPENAI_API_KEY` 或 `OPENAI_API_KEY`。

## Ollama

如果要改用本地 Ollama，显式传 `--provider ollama`：

```bash
ollama serve
ollama pull qwen3.5:4b
uv run bale --provider ollama --model qwen3.5:4b
```

