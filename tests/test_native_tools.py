import io
import json

import pytest

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale.providers import clients as clientlib
from bale.providers.clients import AnthropicCompatibleModelClient, OpenAICompatibleModelClient, _extract_anthropic_metadata
from bale.tools import BASE_TOOL_SPECS, tool_json_schema


def build_agent(tmp_path, client, **kwargs):
    (tmp_path / "README.md").write_text("demo readme\n", encoding="utf-8")
    return Bale(
        model_client=client,
        workspace=WorkspaceContext.build(tmp_path),
        session_store=SessionStore(tmp_path / ".bale" / "sessions"),
        approval_policy="auto",
        **kwargs,
    )


def test_tool_json_schema_marks_defaults_optional():
    schema = tool_json_schema("read_file", BASE_TOOL_SPECS["read_file"])

    assert schema["name"] == "read_file"
    assert schema["input_schema"]["required"] == ["path"]
    assert schema["input_schema"]["properties"]["start"] == {"type": "integer", "default": 1}
    assert schema["input_schema"]["properties"]["path"] == {"type": "string"}
    list_schema = tool_json_schema("list_files", BASE_TOOL_SPECS["list_files"])
    assert list_schema["input_schema"]["properties"]["path"]["default"] == "."


def test_native_run_sends_tools_and_executes_structured_call(tmp_path):
    client = FakeModelClient(
        [{"tool_calls": [{"name": "read_file", "args": {"path": "README.md"}}]}, "The README says demo readme."],
        native=True,
    )
    agent = build_agent(tmp_path, client, tool_protocol="native")

    answer = agent.ask("what does the readme say?")

    assert answer == "The README says demo readme."
    first, second = client.native_requests
    assert {tool["name"] for tool in first["tools"]} == set(agent.tools)
    assert "<tool>" not in first["system"]
    assert "Call at most one tool per reply" in first["system"]
    assert "Current user request" in first["prompt"]
    assert "demo readme" in second["prompt"]
    # 只读工具没改工作区，system（稳定前缀）两轮完全一样，前缀缓存才可能命中。
    assert first["system"] == second["system"]
    assert agent.session["history"][1]["name"] == "read_file"


def test_native_run_reports_dropped_calls_in_trace_and_history(tmp_path):
    calls = [
        {"name": "read_file", "args": {"path": "README.md"}},
        {"name": "write_file", "args": {"path": "extra.txt", "content": "extra"}},
    ]
    client = FakeModelClient([{"tool_calls": calls}, "done"], native=True)
    agent = build_agent(tmp_path, client, tool_protocol="native")

    assert agent.ask("read the readme") == "done"

    trace = agent.run_store.trace_path(agent.current_task_state).read_text(encoding="utf-8")
    events = [json.loads(line) for line in trace.splitlines()]
    tool, = [event for event in events if event["event"] == "tool_executed"]
    assert tool["name"] == "read_file"
    assert tool["dropped_tool_calls"] == 1
    assert tool["dropped_tool_names"] == ["write_file"]
    assert not (tmp_path / "extra.txt").exists()
    item, = [item for item in agent.session["history"] if item["role"] == "tool"]
    assert "demo readme" in item["content"]
    note = (
        "note: your reply contained 1 more tool call(s) that were not run; "
        "bale runs one tool call per turn, call them again one at a time if still needed."
    )
    assert item["content"].endswith(note)
    assert note in client.native_requests[1]["prompt"]


def test_native_finalization_offers_no_tools(tmp_path):
    client = FakeModelClient(
        [{"tool_calls": [{"name": "list_files", "args": {}}]}, "done listing"],
        native=True,
    )
    agent = build_agent(tmp_path, client, tool_protocol="native", max_steps=1)

    assert agent.ask("list files") == "done listing"
    assert client.native_requests[-1]["tools"] == []


def test_native_request_falls_back_to_text_when_client_lacks_support(tmp_path):
    client = FakeModelClient(["<final>ok</final>"])
    agent = build_agent(tmp_path, client, tool_protocol="native")

    assert agent.tool_protocol == "text"
    assert agent.requested_tool_protocol == "native"
    assert agent.ask("hi") == "ok"


def test_parse_native_reports_only_extra_calls():
    first = {"name": "read_file", "args": {"path": "README.md"}}
    second = {"name": "list_files", "args": {}}
    assert Bale.parse_native({"tool_calls": [first]}) == ("tool", first)
    assert Bale.parse_native({"tool_calls": [first, second]}) == (
        "tool", {**first, "dropped_tool_calls": 1, "dropped_tool_names": ["list_files"]},
    )


def test_parse_native_falls_back_to_text_tags_and_flags_bad_calls():
    assert Bale.parse_native({"text": '<tool>{"name":"list_files","args":{}}</tool>', "tool_calls": []}) == (
        "tool",
        {"name": "list_files", "args": {}},
    )
    assert Bale.parse_native({"text": "<final>yes</final>"}) == ("final", "yes")
    assert Bale.parse_native({"text": "", "tool_calls": [{"name": "read_file", "args": "{broken"}]})[0] == "retry"
    assert Bale.parse_native({"text": "  ", "tool_calls": []})[0] == "retry"


def test_text_mode_prefix_no_longer_changes_with_each_checkpoint(tmp_path):
    client = FakeModelClient(
        [
            '<tool>{"name":"read_file","args":{"path":"README.md"}}</tool>',
            '<tool>{"name":"list_files","args":{}}</tool>',
            "<final>done</final>",
        ]
    )
    agent = build_agent(tmp_path, client)

    agent.ask("look around")

    prefix = agent.context_manager.last_prefix_text
    assert "Task checkpoint:" not in prefix
    assert all(prompt.startswith(prefix) for prompt in client.prompts)
    assert "Task checkpoint:" in client.prompts[-1]


class _FakeResponse(io.BytesIO):
    headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _capture_urlopen(monkeypatch, response_body):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        captured["url"] = request.full_url
        return _FakeResponse(json.dumps(response_body).encode("utf-8"))

    monkeypatch.setattr(clientlib.urllib.request, "urlopen", fake_urlopen)
    return captured


def test_anthropic_complete_with_tools_payload_and_parsing(monkeypatch):
    captured = _capture_urlopen(
        monkeypatch,
        {
            "content": [
                {"type": "thinking", "thinking": "..."},
                {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "a.py"}},
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 20, "output_tokens": 5, "cache_read_input_tokens": 80},
        },
    )
    client = AnthropicCompatibleModelClient("m", "https://example.test/anthropic", "key", 0.2, 10)
    tools = [tool_json_schema("read_file", BASE_TOOL_SPECS["read_file"])]

    turn = client.complete_with_tools("SYSTEM", "USER", tools, 256)

    assert captured["url"].endswith("/v1/messages")
    assert captured["payload"]["system"] == "SYSTEM"
    assert captured["payload"]["messages"][0]["content"][0]["text"] == "USER"
    assert captured["payload"]["tools"][0]["input_schema"]["required"] == ["path"]
    assert captured["payload"]["tool_choice"]["disable_parallel_tool_use"] is True
    assert turn == {"text": "", "tool_calls": [{"name": "read_file", "args": {"path": "a.py"}}]}
    assert client.last_completion_metadata["input_tokens"] == 100
    assert client.last_completion_metadata["cached_tokens"] == 80


def test_openai_complete_with_tools_payload_and_parsing(monkeypatch):
    captured = _capture_urlopen(
        monkeypatch,
        {
            "output": [{"type": "function_call", "name": "search", "arguments": '{"pattern": "TODO"}', "call_id": "c1"}],
            "usage": {"input_tokens": 50, "output_tokens": 3, "input_tokens_details": {"cached_tokens": 32}},
        },
    )
    client = OpenAICompatibleModelClient("m", "https://example.test", "key", 0.2, 10)
    tools = [tool_json_schema("search", BASE_TOOL_SPECS["search"])]

    turn = client.complete_with_tools("SYSTEM", "USER", tools, 256)

    assert captured["payload"]["instructions"] == "SYSTEM"
    assert captured["payload"]["tools"][0] == {
        "type": "function",
        "name": "search",
        "description": BASE_TOOL_SPECS["search"]["description"],
        "parameters": tools[0]["input_schema"],
    }
    assert turn["tool_calls"] == [{"name": "search", "args": {"pattern": "TODO"}}]
    assert client.last_completion_metadata["cached_tokens"] == 32


def test_anthropic_metadata_reports_deepseek_cache_hits_only_when_present():
    with_cache = _extract_anthropic_metadata({"usage": {"input_tokens": 100, "prompt_cache_hit_tokens": 64}})
    without_cache = _extract_anthropic_metadata({"usage": {"input_tokens": 100}})

    assert with_cache["cached_tokens"] == 64
    assert with_cache["input_tokens"] == 100
    assert "cached_tokens" not in without_cache


@pytest.mark.parametrize(
    "text",
    [
        '<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="read_file">\n<｜｜DSML｜｜ parameter name="path" string="true">cache.py</｜｜DSML｜｜ parameter>',
        '<function_calls><invoke name="read_file"><parameter name="path">a.py</parameter></invoke></function_calls>',
        '<tool_call>{"name": "read_file"}</tool_call>',
    ],
)
def test_foreign_tool_call_markup_is_a_format_error_not_a_final_answer(text):
    # 真实模型评测里 deepseek-flash 在文本协议下会写自己原生的 DSML 标记；
    # 以前这被当成最终答案，任务提前结束、也不算格式错误。
    kind, payload = Bale.parse(text)
    assert kind == "retry"
    assert payload.startswith("Runtime notice")
    assert Bale.parse_native({"text": text, "tool_calls": []})[0] == "retry"


def test_plain_answers_mentioning_pipes_are_still_final():
    assert Bale.parse("Fixed it; the parser now splits on | correctly.")[0] == "final"
    assert Bale.parse_native({"text": "Done.", "tool_calls": []})[0] == "final"
