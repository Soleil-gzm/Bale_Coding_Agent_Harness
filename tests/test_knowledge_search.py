import asyncio
import json

import pytest

from bale_harness.agent.messages import ModelResponse, ToolCall
from bale_harness.agent.tools.knowledge_search import (
    SearchKnowledgeTool,
    build_knowledge_tools,
    format_hits,
)
from bale_harness.contracts import ToolResult


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _FakeAsyncClient:
    payload: dict = {"success": True, "results": []}
    last_call: tuple[str, dict] | None = None

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def post(self, endpoint: str, json: dict) -> _FakeResponse:
        _FakeAsyncClient.last_call = (endpoint, json)
        return _FakeResponse(self.payload)


def _hit() -> dict:
    return {
        "content": "ERR_OOM_KILL_001 means query node OOM",
        "metadata": {"source": "runbook.md", "page": 3},
        "source": "runbook.md",
        "chunk_id": "c1",
        "score": 0.82,
    }


def test_tool_spec_is_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "bale_harness.agent.tools.knowledge_search.httpx.AsyncClient",
        _FakeAsyncClient,
    )
    tool = SearchKnowledgeTool("http://kb.local")
    assert tool.spec.name == "search_knowledge"
    assert tool.spec.side_effect == "read"
    assert tool.spec.concurrency_safe is True
    assert tool.spec.parameters["required"] == ["query"]


def test_build_knowledge_tools_disabled_without_url() -> None:
    assert build_knowledge_tools(None) == []
    assert build_knowledge_tools("") == []


def test_build_knowledge_tools_creates_one_tool() -> None:
    tools = build_knowledge_tools("http://kb.local", default_collection="docs")
    assert len(tools) == 1
    assert tools[0]._default_collection == "docs"


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"query": "   "},
        {"query": "ok", "collection": ""},
        {"query": "ok", "top_k": 0},
        {"query": "ok", "top_k": 21},
        {"query": "ok", "top_k": "5"},
    ],
)
def test_validate_arguments_rejects_bad_input(arguments: dict) -> None:
    tool = SearchKnowledgeTool("http://kb.local")
    with pytest.raises(ValueError):
        tool.validate_arguments(arguments)


def test_execute_posts_expected_payload_and_formats_hits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "bale_harness.agent.tools.knowledge_search.httpx.AsyncClient",
        _FakeAsyncClient,
    )
    _FakeAsyncClient.payload = {"success": True, "results": [_hit()]}
    tool = SearchKnowledgeTool("http://kb.local/", default_collection="docs")

    result = asyncio.run(
        tool.execute({"query": "oom code", "collection": "runbooks", "top_k": 3})
    )

    assert result.status == "success"
    assert _FakeAsyncClient.last_call == (
        "http://kb.local/api/vector/search",
        {"query": "oom code", "collection_name": "runbooks", "k": 3},
    )
    assert "runbook.md#c1" in result.content
    assert "score=0.820" in result.content
    assert "ERR_OOM_KILL_001" in result.content
    assert result.metadata["hits"] == 1


def test_execute_uses_default_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "bale_harness.agent.tools.knowledge_search.httpx.AsyncClient",
        _FakeAsyncClient,
    )
    _FakeAsyncClient.payload = {"success": True, "results": []}
    tool = SearchKnowledgeTool("http://kb.local", default_collection="docs")

    result = asyncio.run(tool.execute({"query": "nothing"}))

    assert result.status == "success"
    assert "no matches" in result.content
    assert _FakeAsyncClient.last_call[1]["collection_name"] == "docs"
    assert _FakeAsyncClient.last_call[1]["k"] == 5


def test_execute_reports_service_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "bale_harness.agent.tools.knowledge_search.httpx.AsyncClient",
        _FakeAsyncClient,
    )
    _FakeAsyncClient.payload = {"success": False, "message": "collection missing"}
    tool = SearchKnowledgeTool("http://kb.local")

    result = asyncio.run(tool.execute({"query": "anything"}))

    assert result.status == "error"
    assert result.error_code == "search_failed"
    assert "collection missing" in result.content


def test_format_hits_falls_back_to_metadata() -> None:
    hit = {"content": "text", "metadata": {"source": "a.md", "chunk_id": "c9"}}
    rendered = format_hits([hit])
    assert "a.md#c9" in rendered
    assert "text" in rendered


def _search_call(query: str) -> ModelResponse:
    return ModelResponse(
        tool_calls=[
            ToolCall(
                call_id="",
                name="search_knowledge",
                arguments={"query": query},
            )
        ]
    )


def test_cli_run_wires_knowledge_tool_when_configured(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from bale_harness.cli import app
    from bale_harness.providers import FakeProvider

    monkeypatch.setenv("BALE_KNOWLEDGE_URL", "http://kb.local")
    monkeypatch.setattr(
        "bale_harness.agent.tools.knowledge_search.httpx.AsyncClient",
        _FakeAsyncClient,
    )
    _FakeAsyncClient.payload = {"success": True, "results": [_hit()]}
    provider = FakeProvider([_search_call("oom"), ModelResponse(content="done")])
    monkeypatch.setattr("bale_harness.cli.create_provider", lambda _settings: provider)

    result = CliRunner().invoke(
        app,
        ["run", "--message", "find oom", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["tool_calls"] == 1
    assert _FakeAsyncClient.last_call[0] == "http://kb.local/api/vector/search"


def test_http_wires_knowledge_tool_when_configured(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from bale_harness.http import create_app
    from bale_harness.providers import FakeProvider
    from bale_harness.settings import Settings

    monkeypatch.setattr(
        "bale_harness.agent.tools.knowledge_search.httpx.AsyncClient",
        _FakeAsyncClient,
    )
    _FakeAsyncClient.payload = {"success": True, "results": [_hit()]}
    settings = Settings(
        _env_file=None,
        provider="fake",
        knowledge_url="http://kb.local",
    )
    provider = FakeProvider([_search_call("oom"), ModelResponse(content="done")])
    app_instance = create_app(settings=settings, provider=provider)

    with TestClient(app_instance) as client:
        response = client.post(
            "/v1/runs",
            json={
                "message": "find oom",
                "workspace": str(tmp_path),
                "shadow_git": False,
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["answer"] == "done"
    assert _FakeAsyncClient.last_call[0] == "http://kb.local/api/vector/search"
