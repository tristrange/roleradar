"""Shared synthetic MCP-over-HTTP mock for the M04F tests (no network).

`MockMcpServer` speaks just enough JSON-RPC 2.0 / Streamable-HTTP for the
pinned `mcp` SDK client: initialize, notifications/initialized (202) and
tools/call with `structuredContent`. It records every request (method, parsed
body) so tests can assert the EXACT physical HTTP attempts and the search
arguments sent. `hooks` allow per-request behavior overrides (429 with
Retry-After, redirects, oversize bodies, slow drips).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx2

ENDPOINT = "https://careersdenmark.example/api/mcp"


class MockMcpServer:
    def __init__(
        self,
        pages: list[dict[str, Any]],
        *,
        endpoint: str = ENDPOINT,
        session_id: str = "synthetic-session-1",
    ) -> None:
        self.pages = pages
        self.endpoint = endpoint
        self.session_id = session_id
        self.requests: list[dict[str, Any]] = []
        # hook(request_record, body) -> httpx2.Response | None (None = default)
        self.hooks: list[Callable[[dict[str, Any], dict[str, Any]], httpx2.Response | None]] = []

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handler)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        body: dict[str, Any] = {}
        try:
            body = json.loads(request.content.decode()) if request.content else {}
        except ValueError:
            body = {}
        record = {
            "method": request.method,
            "url": str(request.url),
            "jsonrpc_method": body.get("method"),
            "id": body.get("id"),
            "params": body.get("params"),
        }
        self.requests.append(record)
        for hook in self.hooks:
            custom = hook(record, body)
            if custom is not None:
                return custom
        return self._default(record, body)

    def _default(self, record: dict[str, Any], body: dict[str, Any]) -> httpx2.Response:
        method = body.get("method")
        rid = body.get("id")
        if method == "initialize":
            return httpx2.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "serverInfo": {"name": "Careers Denmark", "version": "synthetic"},
                    },
                },
                headers={"mcp-session-id": self.session_id, "content-type": "application/json"},
            )
        if method == "notifications/initialized":
            return httpx2.Response(202, headers={"content-type": "application/json"})
        if method == "tools/call":
            args = (body.get("params") or {}).get("arguments") or {}
            cursor = args.get("cursor")
            page = self.pages[1] if cursor and len(self.pages) > 1 else self.pages[0]
            return httpx2.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "content": [],
                        "structuredContent": page,
                        "isError": False,
                    },
                },
                headers={"content-type": "application/json"},
            )
        return httpx2.Response(
            400, json={"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}}
        )

    # -- assertion helpers -------------------------------------------------

    def post_methods(self) -> list[str | None]:
        return [r["jsonrpc_method"] for r in self.requests if r["method"] == "POST"]

    def search_arguments(self) -> list[dict[str, Any]]:
        return [
            ((r["params"] or {}).get("arguments") or {})
            for r in self.requests
            if r["jsonrpc_method"] == "tools/call"
        ]


def job(
    job_id: int,
    title: str = "Synthetic Role",
    company: str = "Synthetic ApS",
    location: str | None = "Copenhagen",
    original_url: str | None = "https://employer.example/jobs/1",
    posted_at: str | None = "2026-12-01",
    source: str | None = "Synthetic ATS",
    **extra: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": job_id,
        "title": title,
        "company": company,
        "posted_at": posted_at,
        "excerpt": f"ZZSYNTH-EXCERPT-{job_id} never mapped",
    }
    if location is not None:
        row["location"] = location
    if original_url is not None:
        row["original_url"] = original_url
    if source is not None:
        row["source"] = source
    row.update(extra)
    return row


def page(jobs: list[dict[str, Any]], next_cursor: str | None = None) -> dict[str, Any]:
    return {"jobs": jobs, "next_cursor": next_cursor}


class ChunkStream(httpx2.AsyncByteStream):
    """A real async byte stream yielding fixed chunks (for payload-cap tests)."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        return None
