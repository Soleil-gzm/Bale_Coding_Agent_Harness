"""工具检索：工具很多时，不把所有工具都塞进 prompt。

tool_loading="deferred" 时，内置工具始终可见；MCP 等外部工具先藏起来，
只给模型一个 tool_search 工具。模型按关键词搜，命中的工具从下一步起
出现在工具列表里（文本协议写进 prefix，原生协议放进 tools 字段）。

检索用的是关键词打分，不用向量：工具名和描述都很短，词面重合已经够用，
而且结果可解释、可复现。
"""

import math
import re

TOOL_SEARCH_NAME = "tool_search"
DEFAULT_SEARCH_LIMIT = 5

TOOL_SEARCH_SPEC = {
    "schema": {"query": "str", "limit": f"int={DEFAULT_SEARCH_LIMIT}"},
    "risky": False,
    "description": (
        "Load external tools by keyword, e.g. the service name and the action. "
        "Call this before answering that a task is impossible. Matching tools become callable from the next step."
    ),
}


def _tokens(text):
    return {token for token in re.split(r"[^a-z0-9]+", str(text).lower()) if len(token) > 1 and token != "mcp"}


def rank_tools(query, tools, limit=DEFAULT_SEARCH_LIMIT):
    """按 query 给工具打分：工具名里的词权重 2，描述里的词权重 1，再乘 idf。"""
    query_tokens = _tokens(query)
    if not query_tokens or not tools:
        return []
    documents = {name: (_tokens(name), _tokens(tool.get("description", ""))) for name, tool in tools.items()}
    doc_count = len(documents)
    frequency = {}
    for name_tokens, desc_tokens in documents.values():
        for token in name_tokens | desc_tokens:
            frequency[token] = frequency.get(token, 0) + 1
    scored = []
    for name, (name_tokens, desc_tokens) in documents.items():
        score = 0.0
        for token in query_tokens:
            idf = math.log(1 + doc_count / frequency.get(token, doc_count))
            if token in name_tokens:
                score += 2 * idf
            elif token in desc_tokens:
                score += idf
        if score > 0:
            scored.append((score, name))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [name for _, name in scored[: max(1, int(limit))]]


def render_deferred_index(extra_tools):
    """deferred 模式下告诉模型外面有哪些服务。

    只给服务名和工具数，不给每个工具：模型知道该去搜什么，prefix 也不随工具数线性变长。
    用真实模型测过，不给这一段时模型几乎从不调用 tool_search，会直接回答"做不到"。
    """
    if not extra_tools:
        return ""
    counts = {}
    for name in extra_tools:
        parts = name.split("__")
        server = parts[1] if len(parts) >= 3 and parts[0] == "mcp" else "other"
        counts[server] = counts.get(server, 0) + 1
    services = ", ".join(f"{server} ({count})" for server, count in sorted(counts.items()))
    return f"External tools are not listed yet; call {TOOL_SEARCH_NAME} to load the ones you need. Services (tool count): {services}"


def describe_tool(name, tool):
    fields = ", ".join(f"{key}: {value}" for key, value in tool["schema"].items())
    return f"- {name}({fields}) {tool['description']}"
