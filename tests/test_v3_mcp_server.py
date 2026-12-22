"""Agent-Eye v3.0.0 tests for pure-stdlib JSON-RPC 2.0 MCP Server."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from scripts import mcp_server
from scripts.fallback_router import FallbackRouter


def _run_ndjson(
    messages: list[str | dict[str, Any]],
    *,
    mode: str = "full",
    policy: str = "auto",
    approve_tools: bool = False,
    dispatch_fn: Any = None,
) -> list[dict[str, Any]]:
    lines = [m if isinstance(m, str) else json.dumps(m) for m in messages]
    stdin = io.StringIO("\n".join(lines) + "\n")
    stdout = io.StringIO()
    rc = mcp_server.run_mcp_server(
        mode=mode,
        policy=policy,
        approve_tools=approve_tools,
        dispatch_fn=dispatch_fn,
        stdin=stdin,
        stdout=stdout,
    )
    assert rc == 0
    return [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]


def _encode_lsp_frame(obj: dict[str, Any]) -> bytes:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _decode_lsp_frames(raw: bytes) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pos = 0
    while pos < len(raw):
        sep = raw.index(b"\r\n\r\n", pos)
        header = raw[pos:sep].decode("ascii")
        length = int(header.split(":", 1)[1].strip())
        start = sep + 4
        body = raw[start : start + length]
        out.append(json.loads(body.decode("utf-8")))
        pos = start + length
    return out


# ---------------------------------------------------------------------------
# 1. NDJSON + Content-Length Framing & Protocol Lifecycle
# ---------------------------------------------------------------------------

def test_ndjson_lifecycle_and_jsonrpc_errors() -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def _dispatch(cmd: str, args: dict[str, Any]) -> dict[str, Any]:
        seen.append((cmd, args))
        return {"ok": True, "request_id": "r1", "data": {"cmd": cmd}, "warnings": []}

    responses = _run_ndjson(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "doctor", "arguments": {}}},
            "{invalid-json",
            {"jsonrpc": "1.0", "id": 5, "method": "ping"},
            {"jsonrpc": "2.0", "id": 6, "method": "no/such/method"},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "unknown_tool", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "search_tools", "arguments": {"query": "click"}}},
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "file_ops", "arguments": {"action": "read"}}},
            {"jsonrpc": "2.0", "id": 10, "method": "shutdown"},
            {"jsonrpc": "2.0", "method": "exit"},
        ],
        mode="full",
        dispatch_fn=_dispatch,
    )

    by_id = {r["id"]: r for r in responses if r.get("id") is not None}
    assert by_id[1]["result"]["protocolVersion"] == "2025-03-26"
    assert by_id[1]["result"]["serverInfo"] == {"name": "agent-eye", "version": "3.0.0"}
    assert by_id[1]["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert by_id[2]["result"] == {}

    # Full mode exposes 24 strict tools
    tools = by_id[3]["result"]["tools"]
    assert len(tools) == 24
    assert all(t["inputSchema"]["additionalProperties"] is False for t in tools)

    # tools/call wraps payload in MCP content + isError
    call_res = by_id[4]["result"]
    assert call_res["isError"] is False
    assert json.loads(call_res["content"][0]["text"])["data"]["cmd"] == "doctor"
    assert seen[0][0] == "doctor"

    # Standard JSON-RPC error codes
    parse_errs = [r for r in responses if r.get("id") is None]
    assert parse_errs and parse_errs[0]["error"]["code"] == -32700
    assert by_id[5]["error"]["code"] == -32600
    assert by_id[6]["error"]["code"] == -32601
    assert by_id[7]["error"]["code"] == -32602
    assert by_id[8]["error"]["code"] == -32602  # search_tools only in lazy mode
    assert by_id[9]["error"]["code"] == -32602  # missing required 'path'
    assert by_id[10]["result"] is None


def test_content_length_framing_bytes_and_text_with_unicode() -> None:
    payload_bytes = (
        _encode_lsp_frame({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
        + _encode_lsp_frame({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "type", "arguments": {"text": "Xin chào Việt Nam!"}}})
    )
    in_bytes = io.BytesIO(payload_bytes)
    out_bytes = io.BytesIO()
    seen_args: list[dict[str, Any]] = []

    def _dispatch(cmd: str, args: dict[str, Any]) -> dict[str, Any]:
        seen_args.append(args)
        return {"ok": True, "request_id": "r_u", "data": {"cmd": cmd, "text": args["text"]}, "warnings": []}

    assert mcp_server.run_mcp_server(mode="full", dispatch_fn=_dispatch, stdin=in_bytes, stdout=out_bytes) == 0
    decoded = _decode_lsp_frames(out_bytes.getvalue())
    assert len(decoded) == 2
    assert decoded[0]["result"]["protocolVersion"] == "2024-11-05"
    assert json.loads(decoded[1]["result"]["content"][0]["text"])["data"]["text"] == "Xin chào Việt Nam!"
    assert seen_args[0]["text"] == "Xin chào Việt Nam!"

    # Also test text-mode Content-Length framing with multi-byte UTF-8
    txt_in = io.StringIO(payload_bytes.decode("utf-8"))
    txt_out = io.StringIO()
    assert mcp_server.run_mcp_server(mode="full", dispatch_fn=_dispatch, stdin=txt_in, stdout=txt_out) == 0
    decoded_txt = _decode_lsp_frames(txt_out.getvalue().encode("utf-8"))
    assert json.loads(decoded_txt[1]["result"]["content"][0]["text"])["data"]["text"] == "Xin chào Việt Nam!"


# ---------------------------------------------------------------------------
# 2. Lazy Mode + BM25 search_tools
# ---------------------------------------------------------------------------

def test_lazy_mode_bm25_reveal_and_unrevealed_error() -> None:
    called: list[str] = []

    def _dispatch(cmd: str, args: dict[str, Any]) -> dict[str, Any]:
        called.append(cmd)
        return {"ok": True, "request_id": "r_lazy", "data": {"cmd": cmd}, "warnings": []}

    server = mcp_server.MCPServer(mode="lazy", dispatch_fn=_dispatch)

    r1, _ = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r1 is not None
    init_names = [t["name"] for t in r1["result"]["tools"]]
    assert init_names == ["search_tools", "doctor", "snapshot", "events", "recall_context"]

    r2, _ = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "terminal_run", "arguments": {"command": "echo hi"}}})
    assert r2 is not None
    unrev = r2["result"]
    assert unrev["isError"] is True
    assert json.loads(unrev["content"][0]["text"])["error"]["code"] == "TOOL_NOT_REVEALED"
    assert called == []

    # search_tools clamps max_results <= 10 and reveals terminal_run
    r3, _ = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "search_tools", "arguments": {"query": "run shell terminal command background cancel", "max_results": 20}}})
    assert r3 is not None
    s_res = json.loads(r3["result"]["content"][0]["text"])
    assert s_res["ok"] is True
    assert len(s_res["matches"]) <= 10
    assert s_res["matches"][0]["name"] == "terminal_run"
    assert "terminal_run" in s_res["newly_revealed"]

    # Now tools/list includes terminal_run and tools/call succeeds
    r4, _ = server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
    assert r4 is not None
    after_names = [t["name"] for t in r4["result"]["tools"]]
    assert "terminal_run" in after_names
    r5, _ = server.handle_message({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "terminal_run", "arguments": {"command": "echo ok"}}})
    assert r5 is not None and r5["result"]["isError"] is False
    assert called == ["terminal_run"]

    # Downloads search ranks downloads first
    r6, _ = server.handle_message({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "search_tools", "arguments": {"query": "download progress browser"}}})
    assert r6 is not None
    dl_res = json.loads(r6["result"]["content"][0]["text"])
    assert dl_res["matches"][0]["name"] == "downloads"


# ---------------------------------------------------------------------------
# 3. End-to-End MCP Server <-> FallbackRouter (incl. --policy strict)
# ---------------------------------------------------------------------------

def test_mcp_server_end_to_end_with_fallback_router_and_strict_policy(tmp_path: Path) -> None:
    router = FallbackRouter(integrity_tag="medium", state_dir=tmp_path)
    try:
        # 1. Auto mode round-trip: file write/read/list, terminal list, recall_context list, events/stats
        target = tmp_path / "mcp_note.txt"
        auto_res = _run_ndjson(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "file_ops", "arguments": {"action": "write", "path": str(target), "content": "mcp-ok", "base_dir": str(tmp_path)}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "file_ops", "arguments": {"action": "read", "path": str(target), "base_dir": str(tmp_path)}}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "terminal_run", "arguments": {"action": "list"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "recall_context", "arguments": {"action": "list"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "events", "arguments": {"action": "stats"}}},
            ],
            mode="full",
            policy="auto",
            dispatch_fn=router.execute,
        )
        by_id = {r["id"]: json.loads(r["result"]["content"][0]["text"]) for r in auto_res}
        assert by_id[1]["ok"] is True and by_id[1]["data"]["bytes_written"] == 6
        assert by_id[2]["ok"] is True and by_id[2]["data"]["content"] == "mcp-ok"
        assert by_id[3]["ok"] is True and "operations" in by_id[3]["data"]
        assert by_id[4]["ok"] is True and "archives" in by_id[4]["data"]
        assert by_id[5]["ok"] is True and by_id[5]["data"]["total"] >= 4

        # 2. Strict policy WITHOUT approve_tools: denies mutating, allows read-only
        strict_res = _run_ndjson(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "file_ops", "arguments": {"action": "write", "path": str(tmp_path / "blocked.txt"), "content": "no", "base_dir": str(tmp_path)}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "file_ops", "arguments": {"action": "list", "path": ".", "base_dir": str(tmp_path)}}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "recall_context", "arguments": {"action": "list"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "terminal_run", "arguments": {"action": "list"}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "events", "arguments": {"action": "events"}}},
            ],
            mode="full",
            policy="strict",
            approve_tools=False,
            dispatch_fn=router.execute,
        )
        strict_by_id = {r["id"]: r["result"] for r in strict_res}
        assert strict_by_id[1]["isError"] is True
        assert json.loads(strict_by_id[1]["content"][0]["text"])["error"]["code"] == "POLICY_DENIED"
        assert not (tmp_path / "blocked.txt").exists()
        for allowed_id in (2, 3, 4, 5):
            assert strict_by_id[allowed_id]["isError"] is False

        # 3. Strict policy WITH approve_tools=True allows mutating write
        approved = _run_ndjson(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "file_ops", "arguments": {"action": "write", "path": str(tmp_path / "approved.txt"), "content": "yes", "base_dir": str(tmp_path)}}},
            ],
            mode="full",
            policy="strict",
            approve_tools=True,
            dispatch_fn=router.execute,
        )
        assert approved[0]["result"]["isError"] is False
        assert (tmp_path / "approved.txt").read_text(encoding="utf-8") == "yes"
    finally:
        router.shutdown()
