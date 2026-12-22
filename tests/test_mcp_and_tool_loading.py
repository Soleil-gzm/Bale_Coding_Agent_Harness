import json
import sys
from pathlib import Path

import pytest

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale.evaluation.tool_scaling import (
    SCALING_TASKS,
    measure_tool_context,
    render_tool_scaling_markdown,
    run_tool_scaling,
    tool_pool,
)
from bale.mcp import McpError, McpStdioClient, mcp_tool_specs, start_mcp_servers
from bale.tool_executor import ToolExecutor
from bale.tool_search import rank_tools

DEMO_SERVER = Path(__file__).resolve().parents[1] / "examples" / "mcp_demo_server.py"


@pytest.fixture
def demo_client():
    client = McpStdioClient("demo", sys.executable, [str(DEMO_SERVER)], timeout=10).start()
    yield client
    client.close()


def build_agent(tmp_path, client=None, **kwargs):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    return Bale(
        model_client=client or FakeModelClient([]),
        workspace=WorkspaceContext.build(tmp_path),
        session_store=SessionStore(tmp_path / ".bale" / "sessions"),
        **kwargs,
    )


def test_mcp_client_lists_and_calls_tools(demo_client):
    tools = demo_client.list_tools()

    assert [tool["name"] for tool in tools] == ["word_count", "remember"]
    assert demo_client.server_info["name"] == "bale-demo"
    assert demo_client.call_tool("word_count", {"text": "one two three"}) == "3"
    with pytest.raises(McpError, match="unknown tool"):
        demo_client.call_tool("nope", {})


def test_mcp_tools_go_through_the_same_gate(tmp_path, demo_client):
    specs = mcp_tool_specs(demo_client)
    assert specs["mcp__demo__word_count"]["risky"] is False  # readOnlyHint
    assert specs["mcp__demo__remember"]["risky"] is True
    agent = build_agent(tmp_path, approval_policy="never", extra_tools=specs)
    executor = ToolExecutor(agent)

    ok = executor.execute("mcp__demo__word_count", {"text": "a b"})
    denied = executor.execute("mcp__demo__remember", {"note": "x"})
    invalid = executor.execute("mcp__demo__word_count", {})
    wrong_type = executor.execute("mcp__demo__word_count", {"text": 3})

    assert ok.content == "2"
    assert denied.metadata["tool_error_code"] == "approval_denied"
    assert invalid.metadata["tool_error_code"] == "invalid_arguments"
    assert "missing required arguments: text" in invalid.content
    assert "must be string" in wrong_type.content


def test_start_mcp_servers_from_config(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"demo": {"command": sys.executable, "args": [str(DEMO_SERVER)]}}}), encoding="utf-8")

    clients, specs = start_mcp_servers(config)
    try:
        assert set(specs) == {"mcp__demo__word_count", "mcp__demo__remember"}
    finally:
        for client in clients:
            client.close()


def test_deferred_loading_hides_external_tools_until_searched(tmp_path):
    pool = tool_pool(50)
    client = FakeModelClient(
        [
            '<tool>{"name":"tool_search","args":{"query":"weather forecast"}}</tool>',
            '<tool>{"name":"mcp__weather__get_forecast","args":{"city":"Paris"}}</tool>',
            "<final>sunny</final>",
        ]
    )
    agent = build_agent(tmp_path, client, approval_policy="auto", extra_tools=pool, tool_loading="deferred")

    assert "mcp__weather__get_forecast" not in agent.visible_tools()
    assert "tool_search" in agent.visible_tools()

    assert agent.ask("weather in Paris?") == "sunny"

    assert "mcp__weather__get_forecast" not in client.prompts[0]
    assert "mcp__weather__get_forecast" in client.prompts[1]
    assert agent.session["history"][-2]["name"] == "mcp__weather__get_forecast"
    assert "mcp__weather__get_forecast" in agent.session["activated_tools"]


def test_deferred_loading_native_definitions_grow_only_after_search(tmp_path):
    agent = build_agent(tmp_path, FakeModelClient([], native=True), extra_tools=tool_pool(50), tool_loading="deferred", tool_protocol="native")
    before = {definition["name"] for definition in agent.native_tool_definitions()}

    agent.run_tool_search({"query": "translate text language"})

    after = {definition["name"] for definition in agent.native_tool_definitions()}
    assert "mcp__translate__translate_text" not in before
    assert "mcp__translate__translate_text" in after


def test_deferred_prefix_lists_services_not_tools(tmp_path):
    agent = build_agent(tmp_path, extra_tools=tool_pool(150), tool_loading="deferred", tool_protocol="native")

    assert "weather (" in agent.prefix and "tool_search" in agent.prefix
    assert "mcp__weather__get_forecast" not in agent.prefix


def test_text_prompt_keeps_service_index_with_many_tools(tmp_path):
    agent = build_agent(tmp_path, extra_tools=tool_pool(300), tool_loading="deferred")

    prompt, _ = agent._build_prompt_and_metadata("check the weather")

    # 文本协议的 prefix 超预算时从尾部截，服务目录在尾部，要确认它没被截掉。
    assert "weather (" in prompt and "translate (" in prompt


def test_rank_tools_prefers_name_matches():
    ranked = rank_tools("close support ticket", tool_pool(150), limit=3)

    assert ranked[0] == "mcp__tickets__close_ticket"


def test_skills_show_index_in_prefix_and_load_body_on_demand(tmp_path):
    skill_dir = tmp_path / ".bale" / "skills" / "release-notes"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: release-notes\ndescription: How to write release notes\n---\nStep 1: read CHANGELOG.md SECRET-BODY\n",
        encoding="utf-8",
    )
    agent = build_agent(tmp_path, approval_policy="auto")

    assert "release-notes: How to write release notes" in agent.prefix
    assert "SECRET-BODY" not in agent.prefix
    result = ToolExecutor(agent).execute("load_skill", {"name": "release-notes"})
    assert "SECRET-BODY" in result.content
    missing = ToolExecutor(agent).execute("load_skill", {"name": "nope"})
    assert missing.metadata["tool_status"] == "error"


def test_measure_tool_context_shows_deferred_loading_is_flat():
    context = measure_tool_context(sizes=(5, 150), tool_protocol="native")
    rows = {(row["mode"], row["size"]): row for row in context["rows"]}

    # deferred 模式只多出服务目录，随服务数增长，不随工具数增长。
    assert rows[("deferred", 150)]["total_chars"] - rows[("deferred", 5)]["total_chars"] < 1000
    assert rows[("all", 150)]["total_chars"] > 5 * rows[("deferred", 150)]["total_chars"]
    assert "| deferred | 150 |" in render_tool_scaling_markdown(context=context)


def test_run_tool_scaling_scores_first_real_tool_call():
    def factory(task, size, mode):
        call = {"name": task["expected"], "args": {"path": "README.md"} if task["expected"] == "read_file" else {}}
        if task["expected"] == "search":
            call["args"] = {"pattern": "TODO"}
        outputs = [f"<tool>{json.dumps(call)}</tool>", "<final>done</final>"]
        if mode == "deferred" and task["expected"].startswith("mcp__"):
            search = {"name": "tool_search", "args": {"query": task["expected"].split("__")[-1].replace("_", " ")}}
            outputs.insert(0, f"<tool>{json.dumps(search)}</tool>")
        return FakeModelClient(outputs)

    result = run_tool_scaling(factory, sizes=(50,), tasks=SCALING_TASKS)

    for group in result["summary"]:
        assert group["accuracy"] == 1.0, group
    deferred = next(group for group in result["summary"] if group["mode"] == "deferred")
    assert deferred["searches"] == 5
