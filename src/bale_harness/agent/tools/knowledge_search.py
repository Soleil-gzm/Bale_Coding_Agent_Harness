"""External knowledge-base search tool.

Queries a bale-knowledge HTTP service's read-only ``/api/vector/search``
endpoint and renders ranked hits as context for the agent. The service owns
ingestion, embedding and vector search; this tool only reads search results.
"""

import time
from typing import Any

import httpx

from bale_harness.agent.messages import ToolSpec
from bale_harness.agent.tools.common import (
    MAX_OUTPUT_CHARS,
    error,
    success,
    truncate,
)
from bale_harness.agent.tools.registry import BaseTool
from bale_harness.contracts import ToolResult

DEFAULT_COLLECTION = "agent_rag"
DEFAULT_TOP_K = 5
MAX_TOP_K = 20


def format_hits(hits: list[dict[str, Any]]) -> str:
    """Render ranked hits as ``source#chunk_id score=...`` headers + snippets."""
    blocks: list[str] = []
    for hit in hits:
        source = hit.get("source") or hit.get("metadata", {}).get("source") or "?"
        chunk_id = hit.get("chunk_id") or hit.get("metadata", {}).get("chunk_id")
        header = f"{source}#{chunk_id}" if chunk_id else str(source)
        score = hit.get("score")
        if isinstance(score, (int, float)):
            header += f" score={float(score):.3f}"
        blocks.append(header)
        content = hit.get("content", "")
        blocks.extend(f"  {line}" for line in str(content).splitlines())
    return "\n".join(blocks)


class SearchKnowledgeTool(BaseTool):
    """Search an external knowledge base through its read-only search API."""

    spec = ToolSpec(
        name="search_knowledge",
        description=(
            "Search an external document knowledge base for facts that are not "
            "in the current workspace (architecture docs, runbooks, API manuals, "
            "decision records). Returns ranked excerpts with source and chunk id."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "collection": {"type": "string"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": MAX_TOP_K},
            },
            "required": ["query"],
        },
        side_effect="read",
        concurrency_safe=True,
        timeout_ms=60_000,
    )

    def __init__(
        self,
        base_url: str,
        *,
        default_collection: str = DEFAULT_COLLECTION,
        timeout: float = 30.0,
    ) -> None:
        self._endpoint = f"{base_url.rstrip('/')}/api/vector/search"
        self._default_collection = default_collection
        self._timeout = timeout

    def validate_arguments(self, arguments: dict[str, Any]) -> None:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        collection = arguments.get("collection", self._default_collection)
        if not isinstance(collection, str) or not collection.strip():
            raise ValueError("collection must be a non-empty string")
        top_k = arguments.get("top_k", DEFAULT_TOP_K)
        if isinstance(top_k, bool) or not isinstance(top_k, int):
            raise ValueError("top_k must be an integer")
        if not 1 <= top_k <= MAX_TOP_K:
            raise ValueError(f"top_k must be between 1 and {MAX_TOP_K}")

    async def execute(self, arguments: dict[str, Any]) -> ToolResult:
        start = time.perf_counter()
        query = arguments["query"]
        collection = arguments.get("collection", self._default_collection)
        top_k = arguments.get("top_k", DEFAULT_TOP_K)
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    self._endpoint,
                    json={"query": query, "collection_name": collection, "k": top_k},
                )
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPError as exc:
            return error(
                "search_knowledge",
                f"knowledge service error: {exc}",
                "service_error",
                start,
            )
        except ValueError as exc:
            return error(
                "search_knowledge", f"invalid response: {exc}", "bad_response", start
            )

        if not payload.get("success"):
            message = payload.get("message", "search failed")
            return error("search_knowledge", str(message), "search_failed", start)

        hits = payload.get("results") or []
        content = format_hits(hits) if hits else f"no matches for {query.strip()!r}"
        content, output_truncated = truncate(content, MAX_OUTPUT_CHARS)
        return success(
            "search_knowledge",
            content,
            metadata={
                "query": query,
                "collection": collection,
                "hits": len(hits),
            },
            truncated=output_truncated,
            start=start,
        )


def build_knowledge_tools(
    base_url: str | None,
    *,
    default_collection: str = DEFAULT_COLLECTION,
) -> list[SearchKnowledgeTool]:
    """Return the knowledge tool when a service URL is configured."""
    if not base_url:
        return []
    return [SearchKnowledgeTool(base_url, default_collection=default_collection)]
