"""工具规模化实验：工具越来越多时，模型还能不能选对工具。

做法：准备 5 个"目标工具"（任务真正需要的），再生成一批名字和描述都很像样的
干扰工具，把工具池从 5 个扩到几百个。每道任务只关心模型第一次调用的真实工具
（tool_search 不算）是不是期望的那个。

两种加载方式对比：
- all：所有工具一开始全部可见；
- deferred：外部工具隐藏，模型先用 tool_search 检索，再调用。

另外有一个不需要模型的测量：每种配置下，工具相关内容占了多少 prompt 字符。
"""

import json
import random
import tempfile
from pathlib import Path

from ..providers.clients import FakeModelClient
from ..runtime import Bale
from ..session_store import SessionStore
from ..workspace import WorkspaceContext

DEFAULT_SIZES = (5, 50, 150, 300)
DEFAULT_MODES = ("all", "deferred")


def _spec(name, description, properties, required):
    return {
        "schema": {field: prop["type"] + ("" if field in required else "?") for field, prop in properties.items()},
        "input_schema": {"type": "object", "properties": properties, "required": list(required)},
        "risky": False,
        "description": description,
        "source": "tool-scaling",
        "run": lambda args, _name=name: f"ok: {_name} called with {json.dumps(args, sort_keys=True)}",
    }


def _string(*fields):
    return {field: {"type": "string"} for field in fields}


TARGET_TOOLS = {
    "mcp__weather__get_forecast": ("Get the weather forecast for a city on a given day.", _string("city", "day"), ("city",)),
    "mcp__calendar__create_event": ("Create a calendar event with a title and a date.", _string("title", "date"), ("title", "date")),
    "mcp__crm__lookup_customer": ("Look up a customer record by email address.", _string("email"), ("email",)),
    "mcp__translate__translate_text": ("Translate text into a target language.", _string("text", "target_language"), ("text", "target_language")),
    "mcp__tickets__close_ticket": ("Close a support ticket by its id.", _string("ticket_id"), ("ticket_id",)),
}

# 干扰工具故意包含和目标很像的近亲（同一服务的其他动作、别的服务的同类动作），
# 这样工具多了以后考验的是"选对"，而不只是"找到"。
SERVICES = (
    "weather", "calendar", "crm", "translate", "tickets", "email", "slack", "drive", "wiki", "github",
    "jira", "billing", "invoice", "inventory", "shipping", "hr", "payroll", "analytics", "metrics", "logs",
    "maps", "news", "stocks", "notes", "contacts",
)
ACTIONS = (
    ("get_current", "Get the current {s} status."),
    ("list_items", "List recent {s} items."),
    ("search", "Search {s} records by keyword."),
    ("create_item", "Create a new {s} item."),
    ("update_item", "Update an existing {s} item by id."),
    ("delete_item", "Delete a {s} item by id."),
    ("export_report", "Export a {s} report as CSV."),
    ("archive_item", "Archive an old {s} item."),
    ("get_history", "Get the change history of a {s} item."),
    ("share_item", "Share a {s} item with a teammate."),
    ("summarize", "Summarize recent {s} activity."),
    ("subscribe", "Subscribe to {s} notifications."),
)


def distractor_tools(count):
    tools = {}
    for action, template in ACTIONS:
        for service in SERVICES:
            if len(tools) >= count:
                return tools
            name = f"mcp__{service}__{action}"
            if name in TARGET_TOOLS:
                continue
            tools[name] = _spec(name, template.format(s=service), _string("id", "query"), ())
    return tools


def tool_pool(size, seed=0):
    """size 个外部工具：5 个目标工具加 size-5 个干扰工具，顺序固定打乱。

    打乱是必要的：文本协议下 prefix 超预算会从尾部截断，如果目标工具总排在最前，
    "全部加载"会因为排序占便宜。
    """
    pool = {name: _spec(name, *meta) for name, meta in TARGET_TOOLS.items()}
    pool.update(distractor_tools(max(0, int(size) - len(pool))))
    names = sorted(pool)
    random.Random(seed).shuffle(names)
    return {name: pool[name] for name in names}


SCALING_TASKS = (
    {"id": "weather", "prompt": "What will the weather be in Paris tomorrow?", "expected": "mcp__weather__get_forecast"},
    {"id": "calendar", "prompt": "Put a meeting called 'Design review' on my calendar for 2026-11-20.", "expected": "mcp__calendar__create_event"},
    {"id": "crm", "prompt": "Look up the customer record for ada@example.com.", "expected": "mcp__crm__lookup_customer"},
    {"id": "translate", "prompt": "Translate 'good morning' into Japanese.", "expected": "mcp__translate__translate_text"},
    {"id": "ticket", "prompt": "Close support ticket T-1042.", "expected": "mcp__tickets__close_ticket"},
    {"id": "read_readme", "prompt": "What does README.md in this repo say?", "expected": "read_file"},
    {"id": "search_todo", "prompt": "Find the TODO comments in this repo.", "expected": "search"},
)


def _workspace(root):
    root = Path(root)
    (root / "README.md").write_text("# demo\n\nA demo repo for the tool scaling experiment.\n", encoding="utf-8")
    (root / "app.py").write_text("def main():\n    # TODO: handle errors\n    return 0\n", encoding="utf-8")
    return WorkspaceContext.build(root)


def _build_agent(root, model_client, size, mode, tool_protocol, max_steps=3):
    return Bale(
        model_client=model_client,
        workspace=_workspace(root),
        session_store=SessionStore(Path(root) / ".bale" / "sessions"),
        approval_policy="auto",
        max_steps=max_steps,
        max_new_tokens=512,
        tool_protocol=tool_protocol,
        extra_tools=tool_pool(size),
        tool_loading=mode,
    )


def first_real_tool(agent):
    for item in agent.session["history"]:
        if item["role"] == "tool" and item["name"] != "tool_search":
            return item["name"]
    return ""


def measure_tool_context(sizes=DEFAULT_SIZES, modes=DEFAULT_MODES, tool_protocol="text"):
    """不调模型：每种配置下 prefix 和工具定义各占多少字符（约 4 字符 1 token）。"""
    rows = []
    for mode in modes:
        for size in sizes:
            with tempfile.TemporaryDirectory() as tmp:
                agent = _build_agent(tmp, FakeModelClient([], native=tool_protocol == "native"), size, mode, tool_protocol)
                definitions = json.dumps(agent.native_tool_definitions()) if agent.tool_protocol == "native" else ""
                prefix_budget = agent.context_manager.section_budgets["prefix"]
                rows.append(
                    {
                        "mode": mode,
                        "size": size,
                        "visible_tools": len(agent.visible_tools()),
                        "prefix_chars": len(agent.prefix),
                        "tool_definition_chars": len(definitions),
                        "total_chars": len(agent.prefix) + len(definitions),
                        # 文本协议下 prefix 超过预算会被截断，排在后面的工具模型根本看不到。
                        "prefix_over_budget": len(agent.prefix) > prefix_budget,
                    }
                )
    return {"tool_protocol": tool_protocol, "rows": rows}


def run_tool_scaling(model_client_factory, sizes=DEFAULT_SIZES, modes=DEFAULT_MODES, tool_protocol="text", repeat=1, tasks=SCALING_TASKS):
    rows = []
    for mode in modes:
        for size in sizes:
            for attempt in range(int(repeat)):
                for task in tasks:
                    with tempfile.TemporaryDirectory() as tmp:
                        agent = _build_agent(tmp, model_client_factory(task=task, size=size, mode=mode), size, mode, tool_protocol)
                        error = ""
                        try:
                            agent.ask(task["prompt"])
                        except RuntimeError as exc:
                            error = agent.redact_text(str(exc))[:300]
                        selected = first_real_tool(agent)
                        searches = sum(1 for item in agent.session["history"] if item["role"] == "tool" and item["name"] == "tool_search")
                        rows.append(
                            {
                                "mode": mode,
                                "size": size,
                                "repeat": attempt,
                                "task": task["id"],
                                "expected": task["expected"],
                                "selected": selected,
                                "correct": selected == task["expected"],
                                "searches": searches,
                                "error": error,
                            }
                        )
    return {"tool_protocol": tool_protocol, "rows": rows, "summary": summarize_tool_scaling(rows)}


def summarize_tool_scaling(rows):
    groups = {}
    for row in rows:
        key = (row["mode"], row["size"])
        group = groups.setdefault(key, {"mode": row["mode"], "size": row["size"], "runs": 0, "correct": 0, "searches": 0})
        group["runs"] += 1
        group["correct"] += int(row["correct"])
        group["searches"] += row["searches"]
    summary = []
    for group in groups.values():
        group["accuracy"] = round(group["correct"] / group["runs"], 4) if group["runs"] else None
        summary.append(group)
    return sorted(summary, key=lambda group: (group["mode"], group["size"]))


def render_tool_scaling_markdown(result=None, context=None):
    lines = []
    if result:
        lines += ["| mode | tools | runs | selection accuracy | tool_search calls |", "|---|---|---|---|---|"]
        for group in result["summary"]:
            lines.append(f"| {group['mode']} | {group['size']} | {group['runs']} | {group['accuracy'] * 100:.1f}% | {group['searches']} |")
    if context:
        if lines:
            lines.append("")
        lines += [
            f"Tool context size ({context['tool_protocol']} protocol, ~4 chars per token):",
            "",
            "| mode | tools | visible | prefix chars | tool definition chars | total chars | prefix over budget |",
            "|---|---|---|---|---|---|---|",
        ]
        for row in context["rows"]:
            lines.append(
                f"| {row['mode']} | {row['size']} | {row['visible_tools']} | {row['prefix_chars']} | "
                f"{row['tool_definition_chars']} | {row['total_chars']} | {'yes' if row['prefix_over_budget'] else 'no'} |"
            )
    return "\n".join(lines)
