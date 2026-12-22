"""最小 MCP 客户端：stdio 传输，只用到 initialize、tools/list、tools/call。

MCP server 是一个子进程，双方每行一条 JSON-RPC 2.0 消息。bale 把 server
暴露的工具注册成普通工具（名字是 mcp__<server>__<tool>），所以外部工具和内置
工具走同一道闸口：参数校验、重复调用拦截、审批、工作区快照、trace。

配置文件格式与常见 MCP 客户端一致，需要用 --mcp-config 显式指定：

    {"mcpServers": {"docs": {"command": "python3", "args": ["server.py"], "env": {"TOKEN": "..."}}}}

不自动读取仓库里的配置，因为 MCP server 是任意命令，打开一个陌生仓库不应该就去启动它。
"""

import json
import os
import queue
import re
import subprocess
import threading
from pathlib import Path

PROTOCOL_VERSION = "2025-06-18"
DEFAULT_TIMEOUT = 30
# 交给 server 进程的基础环境变量；其余变量要在配置的 env 里写明。
BASE_ENV_NAMES = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")


class McpError(RuntimeError):
    pass


class McpStdioClient:
    def __init__(self, name, command, args=(), env=None, cwd=None, timeout=DEFAULT_TIMEOUT):
        self.name = name
        self.command = [str(command), *[str(arg) for arg in args]]
        self.env = {key: os.environ[key] for key in BASE_ENV_NAMES if key in os.environ}
        self.env.update({str(key): str(value) for key, value in (env or {}).items()})
        self.cwd = cwd
        self.timeout = timeout
        self.process = None
        self._messages = queue.Queue()
        self._next_id = 0
        self.server_info = {}

    def start(self):
        self.process = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=self.env,
            cwd=self.cwd,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        # 单独的线程负责读 stdout，主线程用带超时的 queue.get 等响应，
        # 这样 server 卡住时不会把 agent 一起卡死。
        threading.Thread(target=self._read_loop, daemon=True).start()
        result = self._request(
            "initialize",
            {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "bale", "version": "0.1"}},
        )
        self.server_info = result.get("serverInfo", {})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def _read_loop(self):
        for line in self.process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._messages.put(json.loads(line))
            except json.JSONDecodeError:
                continue
        self._messages.put(None)

    def _send(self, message):
        if self.process is None or self.process.poll() is not None:
            raise McpError(f"MCP server '{self.name}' is not running")
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def _request(self, method, params=None):
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        while True:
            try:
                message = self._messages.get(timeout=self.timeout)
            except queue.Empty:
                raise McpError(f"MCP server '{self.name}' did not answer {method} within {self.timeout}s") from None
            if message is None:
                raise McpError(f"MCP server '{self.name}' exited while handling {method}")
            # server 发来的通知或别的请求不是我们要的响应，跳过。
            if message.get("id") != request_id or "method" in message:
                continue
            if "error" in message:
                error = message["error"] or {}
                raise McpError(f"MCP {method} failed: {error.get('message', error)}")
            return message.get("result") or {}

    def list_tools(self):
        tools = []
        cursor = None
        while True:
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(result.get("tools", []))
            cursor = result.get("nextCursor")
            if not cursor:
                return tools

    def call_tool(self, name, arguments):
        result = self._request("tools/call", {"name": name, "arguments": arguments or {}})
        parts = []
        for item in result.get("content", []):
            if item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            else:
                parts.append(f"[{item.get('type', 'content')} omitted]")
        if not parts and result.get("structuredContent") is not None:
            parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        text = "\n".join(parts) or "(empty)"
        if result.get("isError"):
            raise McpError(text)
        return text

    def close(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None


def load_mcp_config(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    servers = data.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcpServers must be an object")
    return servers


def mcp_tool_name(server, tool):
    # 原生 tool calling 要求工具名只含字母、数字、下划线和连字符，最长 64。
    name = f"mcp__{server}__{tool}"
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:64]


def _shorthand_schema(input_schema):
    # 文本协议的 prefix 用简写展示参数：必填写类型，可选在类型后加 "?"。
    required = set(input_schema.get("required", []))
    return {
        field: str(prop.get("type", "any")) + ("" if field in required else "?")
        for field, prop in (input_schema.get("properties") or {}).items()
    }


def mcp_tool_specs(client, tools=None):
    """把一个 server 的工具翻译成 bale 工具表里的条目。"""
    specs = {}
    for tool in tools if tools is not None else client.list_tools():
        input_schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
        annotations = tool.get("annotations") or {}
        remote_name = tool["name"]
        specs[mcp_tool_name(client.name, remote_name)] = {
            "schema": _shorthand_schema(input_schema),
            "input_schema": input_schema,
            # 外部工具默认按高风险处理（要审批），除非 server 声明它只读。
            "risky": not bool(annotations.get("readOnlyHint", False)),
            "description": str(tool.get("description", "")).strip() or f"MCP tool {remote_name} from {client.name}",
            "source": f"mcp:{client.name}",
            "run": lambda args, _name=remote_name: client.call_tool(_name, args),
        }
    return specs


def start_mcp_servers(config_path, cwd=None):
    """按配置启动所有 server，返回 (clients, tool_specs)。"""
    clients = []
    specs = {}
    try:
        for name, server in load_mcp_config(config_path).items():
            client = McpStdioClient(
                name,
                server["command"],
                server.get("args", []),
                env=server.get("env"),
                cwd=server.get("cwd", cwd),
                timeout=int(server.get("timeout", DEFAULT_TIMEOUT)),
            ).start()
            clients.append(client)
            specs.update(mcp_tool_specs(client))
    except Exception:
        for client in clients:
            client.close()
        raise
    return clients, specs
