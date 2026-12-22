"""命令行入口。

这个模块负责把“用户怎么启动 bale”翻译成 runtime 能理解的对象：
解析参数、挑模型后端、构建工作区快照、恢复或新建 session，
最后进入 one-shot 或交互式循环。
"""

import argparse
import atexit
import os
import shutil
import sys
import textwrap

from .config import load_project_env, provider_env
from .mascot import PAL, BALE
from .mcp import start_mcp_servers
from .providers.clients import AnthropicCompatibleModelClient, OllamaModelClient, OpenAICompatibleModelClient
from .runtime import Bale, SessionStore
from .session_store import SessionLoadError
from .ui import RunRenderer, Style, pixel_art
from .workspace import WorkspaceContext, middle

DEFAULT_SECRET_ENV_NAMES = (
    "BALE_OPENAI_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_API_TOKEN",
    "BALE_ANTHROPIC_API_KEY",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "BALE_DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEY",
    "BALE_RIGHT_CODES_API_KEY",
    "RIGHT_CODES_API_KEY",
    "GITHUB_PAT",
    "GH_PAT",
)

# 吉祥物：一台小终端，屏幕就是脸，嘴是光标 `_`，头顶一颗天线灯（和 assets/mascot 里的像素图同一个形象）。
# 每行配一条同宽的掩码：a 天线灯和五官（亮粉 PAL[P]），g 机身（浅粉 PAL[t]），d 屏幕边框（dim），空格不上色。
# 所有行一样宽，整块居中，不会一行一行地歪。
WELCOME_ART = (
    ("      (o)      ", "      aaa      "),
    (" .-----'-----. ", " ggggggggggggg "),
    (" | .-------. | ", " g ddddddddd g "),
    (" | | '   ' | | ", " g d a   a d g "),
    (" | |   _   | | ", " g d   a   d g "),
    (" | '-------' | ", " g ddddddddd g "),
    (" '-----------' ", " ggggggggggggg "),
    ("   ''     ''   ", "   gg     gg   "),
)
WELCOME_NAME = "bale"
WELCOME_SUBTITLE = "local coding agent"
WELCOME_STATUS = "calm shell, ready for work"
HELP_COMMANDS = (
    ("/help", "Show this help message."),
    ("/memory", "Show the agent's distilled working memory."),
    ("/session", "Show the path to the saved session file."),
    ("/reset", "Clear the current session history and memory."),
    ("/exit", "Exit the agent."),
)
HELP_DETAILS = textwrap.dedent(
    """\
    Commands:
    /help    Show this help message.
    /memory  Show the agent's distilled working memory.
    /session Show the path to the saved session file.
    /reset   Clear the current session history and memory.
    /exit    Exit the agent.
    """
).strip()


def build_help(style=None):
    style = style or Style(enabled=False)
    if not style.enabled:
        return HELP_DETAILS
    rows = [style.bold("Commands")]
    rows.extend(f"  {style.accent(name.ljust(9))} {style.dim(text)}" for name, text in HELP_COMMANDS)
    return "\n".join(rows)


PROMPT_TEXT = "bale> "


def _enable_line_editing():
    """导入 readline 后 input() 才有方向键、历史记录；Windows 等没有时就跳过。"""
    try:
        import readline  # noqa: F401
    except ImportError:
        pass


def print_error(message, hint="", style=None):
    style = style or Style(sys.stderr)
    mark = style.red(style.symbol("✗", "error:")) if style.enabled else "error:"
    print(f"{mark} {message}", file=sys.stderr)
    if hint:
        print(style.dim(f"hint: {hint}"), file=sys.stderr)


DEFAULT_OLLAMA_MODEL = "qwen3.5:4b"
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OPENAI_MODEL = "gpt-5.4"
DEFAULT_OPENAI_BASE_URL = "https://www.right.codes/codex/v1"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-6"
DEFAULT_ANTHROPIC_BASE_URL = "https://www.right.codes/claude/v1"
DEFAULT_DEEPSEEK_MODEL = "deepseek-flash"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/anthropic"
DEFAULT_PROVIDER = "deepseek"
PROVIDER_CHOICES = ("ollama", "openai", "anthropic", "deepseek")
SECRET_ENV_NAMES_VAR = "BALE_SECRET_ENV_NAMES"


def _effective_provider(args):
    # Provider 选择优先级：
    # 1. 用户显式传入 --provider
    # 2. 项目 .env / shell 里的 BALE_PROVIDER
    # 3. 代码里的默认 provider
    provider = getattr(args, "provider", None) or provider_env(
        "BALE_PROVIDER", default=DEFAULT_PROVIDER
    )
    if provider not in PROVIDER_CHOICES:
        choices = ", ".join(PROVIDER_CHOICES)
        raise ValueError(f"unknown provider: {provider}. expected one of: {choices}")
    return provider


def _effective_model(args, provider):
    # 模型选择优先级：
    # 1. 用户显式传入 --model
    # 2. provider 对应的环境变量
    # 3. 代码里的默认值
    explicit_model = getattr(args, "model", None)
    if explicit_model:
        return explicit_model
    if provider == "openai":
        model = provider_env("BALE_OPENAI_MODEL", ("OPENAI_MODEL",))
        if model:
            return model
        return DEFAULT_OPENAI_MODEL
    if provider == "anthropic":
        model = provider_env("BALE_ANTHROPIC_MODEL", ("ANTHROPIC_MODEL",))
        if model:
            return model
        return DEFAULT_ANTHROPIC_MODEL
    if provider == "deepseek":
        model = provider_env("BALE_DEEPSEEK_MODEL", ("DEEPSEEK_MODEL",))
        if model:
            return model
        return DEFAULT_DEEPSEEK_MODEL
    return DEFAULT_OLLAMA_MODEL


def _configured_secret_names(args):
    configured_secret_names = set(DEFAULT_SECRET_ENV_NAMES)
    configured_secret_names.update(str(name).upper() for name in args.secret_env_names)
    extra_names = os.environ.get(SECRET_ENV_NAMES_VAR, "")
    if extra_names.strip():
        configured_secret_names.update(
            item.strip().upper()
            for item in extra_names.split(",")
            if item.strip()
        )
    return sorted(configured_secret_names)


API_KEY_NAMES = {
    "deepseek": ("BALE_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY"),
    "openai": ("BALE_OPENAI_API_KEY", "BALE_RIGHT_CODES_API_KEY"),
    "anthropic": ("BALE_ANTHROPIC_API_KEY", "BALE_RIGHT_CODES_API_KEY"),
}


def missing_api_key_message(model_client, provider):
    """没配 API key 时返回提示；配了或不需要 key（Ollama）时返回空串。

    在真正发请求之前检查，免得发一次请求、回一个看不懂的 401。
    """
    names = API_KEY_NAMES.get(provider)
    if not names or getattr(model_client, "api_key", "x"):
        return ""
    return f"no API key for provider {provider}: set {names[0]} in .env (copy .env.example) or export " + " / ".join(names)


def _build_model_client(args):
    provider = _effective_provider(args)
    # CLI 只负责把 provider 选择翻译成具体 client。
    # 真正的提示词格式、缓存支持、HTTP 协议差异，都封装在 models.py 里。
    if provider == "openai":
        model = _effective_model(args, provider)
        base_url = getattr(args, "base_url", None) or provider_env("BALE_OPENAI_API_BASE", ("OPENAI_API_BASE",), DEFAULT_OPENAI_BASE_URL)
        api_key = provider_env(
            "BALE_OPENAI_API_KEY",
            ("OPENAI_API_KEY", "BALE_RIGHT_CODES_API_KEY", "RIGHT_CODES_API_KEY", "BALE_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
        )
        return OpenAICompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
        )
    if provider == "anthropic":
        model = _effective_model(args, provider)
        base_url = getattr(args, "base_url", None) or provider_env("BALE_ANTHROPIC_API_BASE", ("ANTHROPIC_API_BASE",), DEFAULT_ANTHROPIC_BASE_URL)
        api_key = provider_env(
            "BALE_ANTHROPIC_API_KEY",
            ("ANTHROPIC_API_KEY", "BALE_RIGHT_CODES_API_KEY", "RIGHT_CODES_API_KEY", "BALE_OPENAI_API_KEY", "OPENAI_API_KEY"),
        )
        return AnthropicCompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
        )
    if provider == "deepseek":
        model = _effective_model(args, provider)
        base_url = getattr(args, "base_url", None) or provider_env("BALE_DEEPSEEK_API_BASE", ("DEEPSEEK_API_BASE",), DEFAULT_DEEPSEEK_BASE_URL)
        api_key = provider_env("BALE_DEEPSEEK_API_KEY", ("DEEPSEEK_API_KEY",))
        return AnthropicCompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
            # 每步都是单轮请求，不需要回放 thinking block；
            # 关掉 thinking 是为了不让思考内容占满单步输出预算。
            thinking={"type": "disabled"},
        )

    model = _effective_model(args, provider)
    host = getattr(args, "host", DEFAULT_OLLAMA_HOST)
    return OllamaModelClient(
        model=model,
        host=host,
        temperature=args.temperature,
        top_p=args.top_p,
        timeout=args.ollama_timeout,
    )


def build_welcome(agent, model, host, style=None):
    # 左边吉祥物，右边名字和运行现场，一共 8 行对 8 行。
    # 先按纯文本排版、补齐宽度，再给其中的片段上色，颜色码不会打乱对齐。
    # 能上色的 UTF-8 终端画像素版（和 README、主站同一张 16×16），其余退回 ASCII 版和 + - | 边框。
    style = style or Style(enabled=False)
    fancy = style.enabled and style.unicode
    width = max(68, min(shutil.get_terminal_size((80, 20)).columns, 84))
    inner = width - 4
    art_width = 16
    lead, gap = 2, 3
    text_width = inner - lead - art_width - gap
    if fancy:
        top_l, top_r, bottom_l, bottom_r, edge, side = "╭", "╮", "╰", "╯", "─", "│"
    else:
        top_l, top_r, bottom_l, bottom_r, edge, side = "+", "+", "+", "+", "=", "|"
    bar = style.dim(side)

    def paint_core(body, tone):
        core = body.strip()
        return body.replace(core, tone(core), 1) if core else body

    def ascii_art_row(text, mask):
        # 和像素版共用 PAL：机身浅粉、天线灯和五官亮粉，屏幕边框仍用 dim。
        # style.rgb 在终端不报 truecolor 时会自动退到最接近的 256 色。
        tones = {
            "a": lambda s: style.rgb(s, fg=PAL["P"]),
            "g": lambda s: style.rgb(s, fg=PAL["t"]),
            "d": style.dim,
        }
        text, mask = text.ljust(art_width), mask.ljust(art_width)
        painted = ""
        i = 0
        while i < len(text):
            j = i
            while j < len(text) and mask[j] == mask[i]:
                j += 1
            chunk = text[i:j]
            painted += tones[mask[i]](chunk) if mask[i] in tones else chunk
            i = j
        return painted

    def info(label, value, tone):
        body = middle(f"{label:<10} {value}", text_width).ljust(text_width)
        return style.dim(body[:10]) + paint_core(body[10:], tone)

    def plain(text, tone):
        return paint_core(middle(text, text_width).ljust(text_width), tone)

    def title():
        name, rest = WELCOME_NAME, "  " + WELCOME_SUBTITLE
        body = middle(name + rest, text_width).ljust(text_width)
        return style.paint(name, "accent", "bold") + paint_core(body[len(name):], style.bold)

    if fancy:
        art = pixel_art(BALE, PAL, style)
    else:
        art = [ascii_art_row(text, mask) for text, mask in WELCOME_ART]
    approval_tone = style.yellow if agent.approval_policy == "auto" else style.green
    text_rows = [
        title(),
        plain(WELCOME_STATUS, style.dim),
        " " * text_width,
        info("WORKSPACE", agent.workspace.cwd, style.bold),
        info("MODEL", model, style.accent),
        info("BRANCH", agent.workspace.branch, style.bold),
        info("APPROVAL", agent.approval_policy, approval_tone),
        info("SESSION", agent.session["id"], style.dim),
    ]
    blank = f"{bar} {' ' * inner} {bar}"
    rows = [blank]
    rows.extend(f"{bar} {' ' * lead}{art_row}{' ' * gap}{text_row} {bar}" for art_row, text_row in zip(art, text_rows))
    rows.append(blank)
    top = style.dim(top_l + edge * (width - 2) + top_r)
    bottom = style.dim(bottom_l + edge * (width - 2) + bottom_r)
    return "\n".join([top, *rows, bottom])


def build_agent(args):
    """根据 CLI 参数装配出一个可运行的 Bale 实例。

    为什么存在：
    命令行参数只是字符串和开关，runtime 需要的是已经装配好的对象图：
    model client、workspace snapshot、session store、secret 配置等。
    这个函数负责把“启动参数”翻译成“agent 运行现场”。

    输入 / 输出：
    - 输入：`argparse` 解析后的 `args`
    - 输出：一个新的 `Bale`，或一个从旧 session 恢复出来的 `Bale`

    在 agent 链路里的位置：
    它是整个程序启动链路里最靠近 runtime 的装配点。`main()` 先调它，
    得到 agent 后，后面无论是 one-shot 还是 REPL 模式，都会落到 `ask()`。
    """
    # 这里是 CLI 到 runtime 的装配点：
    # 先采集工作区快照和加载项目级环境，再整理 secret 名单、模型后端和 session。
    workspace = WorkspaceContext.build(args.cwd)
    load_project_env(workspace.repo_root)
    configured_secret_names = _configured_secret_names(args)
    store = SessionStore(workspace.repo_root + "/.bale/sessions")
    model = _build_model_client(args)
    extra_tools = {}
    if getattr(args, "mcp_config", None):
        clients, extra_tools = start_mcp_servers(args.mcp_config, cwd=workspace.repo_root)
        for client in clients:
            atexit.register(client.close)
    session_id = args.resume
    if session_id == "latest":
        session_id = store.latest()
    if session_id:
        return Bale.from_session(
            model_client=model,
            workspace=workspace,
            session_store=store,
            session_id=session_id,
            approval_policy=args.approval,
            approval_timeout=getattr(args, "approval_timeout", 120),
            tool_protocol=getattr(args, "tool_protocol", "text"),
            extra_tools=extra_tools,
            tool_loading=getattr(args, "tool_loading", "all"),
            max_steps=args.max_steps,
            max_new_tokens=args.max_new_tokens,
            secret_env_names=configured_secret_names,
        )
    return Bale(
        model_client=model,
        workspace=workspace,
        session_store=store,
        approval_policy=args.approval,
        approval_timeout=getattr(args, "approval_timeout", 120),
        tool_protocol=getattr(args, "tool_protocol", "text"),
        extra_tools=extra_tools,
        tool_loading=getattr(args, "tool_loading", "all"),
        max_steps=args.max_steps,
        max_new_tokens=args.max_new_tokens,
        secret_env_names=configured_secret_names,
    )


def build_arg_parser():
    parser = argparse.ArgumentParser(
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        description="Minimal coding agent for DeepSeek, OpenAI-compatible, Anthropic-compatible, or Ollama models.",
    )
    parser.add_argument("prompt", nargs="*", help="Optional one-shot prompt.")
    parser.add_argument("--cwd", default=".", help="Workspace directory.")
    parser.add_argument(
        "--provider",
        choices=PROVIDER_CHOICES,
        default=None,
        help="Model backend to use. Defaults to BALE_PROVIDER or deepseek.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model name override. Defaults to qwen3.5:4b for Ollama, BALE_OPENAI_MODEL for openai, BALE_ANTHROPIC_MODEL for anthropic, and BALE_DEEPSEEK_MODEL for deepseek when set.",
    )
    parser.add_argument("--host", default=DEFAULT_OLLAMA_HOST, help="Ollama server URL.")
    parser.add_argument("--base-url", default=None, help="Provider API base URL for deepseek, openai, or anthropic.")
    parser.add_argument("--ollama-timeout", type=int, default=300, help="Ollama request timeout in seconds.")
    parser.add_argument("--openai-timeout", type=int, default=300, help="OpenAI-compatible request timeout in seconds.")
    parser.add_argument("--resume", default=None, help="Session id to resume or 'latest'.")
    parser.add_argument("--approval", choices=("ask", "auto", "never"), default="ask", help="Approval policy for risky tools.")
    parser.add_argument("--approval-timeout", type=int, default=120, help="Seconds to wait for an approval answer before denying.")
    parser.add_argument("--mcp-config", default=None, help="JSON file with mcpServers to start; their tools join the tool list.")
    parser.add_argument(
        "--tool-loading",
        choices=("all", "deferred"),
        default="all",
        help="deferred hides MCP tools until the model finds them with tool_search.",
    )
    parser.add_argument(
        "--tool-protocol",
        choices=("text", "native"),
        default="text",
        help="How tool calls travel: text tags parsed by bale, or the provider's native tool calling (falls back to text when unsupported).",
    )
    parser.add_argument(
        "--secret-env-name",
        dest="secret_env_names",
        action="append",
        default=[],
        help="Extra environment variable names to treat as secrets for trace/report redaction.",
    )
    parser.add_argument("--max-steps", type=int, default=6, help="Maximum tool/model iterations per request.")
    parser.add_argument("--max-new-tokens", type=int, default=512, help="Maximum model output tokens per step.")
    parser.add_argument("--temperature", type=float, default=0.2, help="Sampling temperature sent to Ollama.")
    parser.add_argument("--top-p", type=float, default=0.9, help="Top-p sampling value sent to Ollama.")
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["replay"]:
        # bale replay <run_id>：只读运行工件做复核，不建 agent、不调模型。
        from .replay import main as replay_main

        return replay_main(argv[1:])
    args = build_arg_parser().parse_args(argv)
    try:
        agent = build_agent(args)
    except SessionLoadError as exc:
        # session 读不出来时给出明确原因并退出，不要甩一屏 traceback，
        # 也不要悄悄新建一个 session，让用户误以为已经恢复成功。
        print_error(str(exc), hint="start a new session without --resume, or pass another session id.")
        return 2
    missing_key = missing_api_key_message(agent.model_client, _effective_provider(args))
    if missing_key:
        print_error(missing_key)
        return 2

    style = Style(sys.stdout)
    # 运行过程画在 stderr 上，最终答案仍然只走 stdout。
    renderer = RunRenderer(stream=sys.stderr, max_steps=agent.max_steps)
    agent.event_listener = renderer
    model = getattr(agent.model_client, "model", getattr(args, "model", DEFAULT_OLLAMA_MODEL))
    host = getattr(agent.model_client, "host", getattr(agent.model_client, "base_url", getattr(args, "host", DEFAULT_OLLAMA_HOST)))
    print(build_welcome(agent, model=model, host=host, style=style))

    def run_turn(prompt):
        print()
        try:
            answer = agent.ask(prompt)
        except RuntimeError as exc:
            renderer.close()
            print_error(str(exc))
            return 1
        except KeyboardInterrupt:
            renderer.close()
            print_error("interrupted", hint="the session is kept; ask again or /exit.")
            return 130
        renderer.close()
        print()
        print(answer)
        return 0

    if args.prompt:
        # one-shot 模式：只跑一次 ask，不进入 REPL 循环。
        prompt = " ".join(args.prompt).strip()
        if prompt:
            return run_turn(prompt)
        return 0

    _enable_line_editing()
    while True:
        # 交互模式：每次读取一条用户输入，交给同一个 agent，
        # 因此 session history 和 working memory 会跨轮延续。
        try:
            prompt_text = "bale › " if style.enabled and style.unicode else PROMPT_TEXT
            user_input = input("\n" + style.prompt(prompt_text)).strip()
        except (EOFError, KeyboardInterrupt):
            print("")
            return 0

        if not user_input:
            continue
        if user_input in {"/exit", "/quit"}:
            return 0
        if user_input == "/help":
            print(build_help(style))
            continue
        if user_input == "/memory":
            print(agent.memory_text())
            continue
        if user_input == "/session":
            print(style.dim(agent.session_path))
            continue
        if user_input == "/reset":
            agent.reset()
            print(f"{style.green(style.symbol('✓', '*'))} session reset" if style.enabled else "session reset")
            continue

        run_turn(user_input)
