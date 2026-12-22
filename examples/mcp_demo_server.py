#!/usr/bin/env python3
"""一个只依赖标准库的最小 MCP server，用来演示和测试 bale 的 MCP 接入。

    {"mcpServers": {"demo": {"command": "python3", "args": ["examples/mcp_demo_server.py"]}}}

提供两个工具：word_count（只读）和 remember（往进程内的列表里记一条，非只读）。
"""
import json
import sys

TOOLS = [
    {
        "name": "word_count",
        "description": "Count the words in a piece of text.",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "remember",
        "description": "Store a short note in the demo server's memory and return all notes.",
        "inputSchema": {"type": "object", "properties": {"note": {"type": "string"}}, "required": ["note"]},
    },
]
NOTES = []


def handle(method, params):
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "bale-demo", "version": "0.1"},
        }
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "word_count":
            return {"content": [{"type": "text", "text": str(len(str(args.get("text", "")).split()))}]}
        if name == "remember":
            NOTES.append(str(args.get("note", "")))
            return {"content": [{"type": "text", "text": "\n".join(NOTES)}]}
        return {"content": [{"type": "text", "text": f"unknown tool: {name}"}], "isError": True}
    raise KeyError(method)


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        if "id" not in message:
            continue  # 通知不需要回复
        try:
            response = {"jsonrpc": "2.0", "id": message["id"], "result": handle(message.get("method"), message.get("params") or {})}
        except KeyError:
            response = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "method not found"}}
        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
