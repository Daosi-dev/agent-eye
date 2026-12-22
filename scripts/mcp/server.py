"""Pure-stdlib JSON-RPC 2.0 MCP stdio server session and framing loop."""

from __future__ import annotations

import argparse
import io
import json
import sys
from typing import Any, Callable, TextIO

from .bm25 import _GLOBAL_BM25
from .tools import (
    CORE_TOOL_SPECS,
    DEFAULT_MAX_SEARCH_RESULTS,
    LAZY_CORE_TOOLS,
    MAX_SEARCH_RESULTS,
    MIN_SEARCH_RESULTS,
    SEARCH_TOOLS_SPEC,
    VALID_MODES,
    ToolSpec,
    _TOOL_BY_NAME,
)

SERVER_NAME = "agent-eye"
SERVER_VERSION = "3.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

VALID_POLICIES = ("auto", "strict")
DispatchFn = Callable[[str, dict[str, Any]], dict[str, Any]]


def _log_err(message: str) -> None:
    try:
        sys.stderr.write(f"[agent-eye-mcp] {message}\n")
        sys.stderr.flush()
    except Exception:
        pass


def _err_obj(code: str, message: str, *, retryable: bool = False, uncertain: bool = False) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message, "retryable": retryable, "uncertain": uncertain}}


def _default_dispatch(cmd: str, args: dict[str, Any]) -> dict[str, Any]:
    """Lazily call ``scripts.cli._send_rpc_with_autostart`` with zero import side effects."""
    try:
        from scripts.cli import _send_rpc_with_autostart
    except ImportError:
        try:
            from cli import _send_rpc_with_autostart  # type: ignore[import-not-found]
        except Exception as exc:
            return _err_obj("DAEMON_UNAVAILABLE", f"Failed to import scripts.cli._send_rpc_with_autostart: {exc}", retryable=True)
    try:
        resp = _send_rpc_with_autostart(cmd, args)
    except Exception as exc:
        return _err_obj("RPC_ERROR", str(exc), retryable=True, uncertain=True)
    if not isinstance(resp, dict):
        return _err_obj("INVALID_DAEMON_RESPONSE", f"Expected dict response from daemon, got {type(resp).__name__}.", uncertain=True)
    return resp


def _jsonrpc_result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _jsonrpc_error(msg_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": err}


def _mcp_tool_response(result: dict[str, Any]) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": not bool(result.get("ok", False))}


def _validate_required(spec: ToolSpec, arguments: dict[str, Any]) -> str | None:
    required = spec.input_schema.get("required")
    if not isinstance(required, list):
        return None
    for key in required:
        if key not in arguments or arguments[key] is None:
            return f"Missing required argument '{key}' for tool '{spec.name}'."
    return None


class MCPServer:
    """Stateful JSON-RPC 2.0 MCP server session handler."""

    def __init__(self, *, mode: str = "full", policy: str = "auto", approve_tools: bool = False, dispatch_fn: DispatchFn | None = None) -> None:
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid mode {mode!r}; expected one of {VALID_MODES}.")
        if policy not in VALID_POLICIES:
            raise ValueError(f"Invalid policy {policy!r}; expected one of {VALID_POLICIES}.")
        self.mode = mode
        self.policy = policy
        self.approve_tools = bool(approve_tools)
        self._dispatch_fn: DispatchFn = dispatch_fn if dispatch_fn is not None else _default_dispatch
        self._revealed: set[str] = set(LAZY_CORE_TOOLS) if mode == "lazy" else set(_TOOL_BY_NAME.keys())
        self._shutdown_requested = False

    @property
    def revealed_tools(self) -> list[str]:
        return [spec.name for spec in CORE_TOOL_SPECS if spec.name in self._revealed]

    def _list_tools(self) -> list[dict[str, Any]]:
        if self.mode == "full":
            return [spec.to_mcp_dict() for spec in CORE_TOOL_SPECS]
        return [SEARCH_TOOLS_SPEC.to_mcp_dict(), *(spec.to_mcp_dict() for spec in CORE_TOOL_SPECS if spec.name in self._revealed)]

    def _handle_search_tools(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return _err_obj("INVALID_QUERY", "Parameter 'query' must be a non-empty string.")
        try:
            max_results = max(MIN_SEARCH_RESULTS, min(MAX_SEARCH_RESULTS, int(arguments.get("max_results", DEFAULT_MAX_SEARCH_RESULTS))))
        except (TypeError, ValueError):
            return _err_obj("INVALID_PARAMS", "Parameter 'max_results' must be an integer between 1 and 10.")

        newly_revealed: list[str] = []
        matches: list[dict[str, Any]] = []
        for spec, score in _GLOBAL_BM25.search(query, max_results=max_results):
            if spec.name not in self._revealed:
                self._revealed.add(spec.name)
                newly_revealed.append(spec.name)
            matches.append({"name": spec.name, "score": score, "summary": spec.summary, "description": spec.description, "inputSchema": spec.input_schema})

        payload: dict[str, Any] = {"ok": True, "query": query, "matches": matches, "newly_revealed": newly_revealed, "revealed_tools": self.revealed_tools}
        if not matches:
            payload["note"] = (
                "No tools matched query. Try keywords such as: window, click, drag, type, "
                "fill, select, scroll, ocr, uia, browser, tabs, download, eval, terminal, file, batch, events, recall."
            )
        return payload

    def handle_message(self, msg: Any) -> tuple[dict[str, Any] | None, bool]:
        """Process one decoded JSON-RPC message. Returns ``(response_or_none, should_exit)``."""
        if not isinstance(msg, dict):
            return _jsonrpc_error(None, JSONRPC_INVALID_REQUEST, "Request must be a JSON object."), False
        msg_id, is_notif = msg.get("id"), "id" not in msg
        if msg.get("jsonrpc") != "2.0":
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_REQUEST, "Missing or invalid 'jsonrpc' field (must be '2.0')."), False
        method = msg.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_REQUEST, "Missing or invalid 'method' field."), False

        params = msg.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            return (None, False) if is_notif else (_jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, "Field 'params' must be an object."), False)

        if method in ("notifications/initialized", "initialized") or method.startswith("notifications/"):
            return (None, method == "notifications/exit")
        if method == "exit":
            return None, True
        if is_notif:
            return None, False

        if method == "initialize":
            cv = params.get("protocolVersion")
            negotiated = cv if isinstance(cv, str) and cv in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            return _jsonrpc_result(msg_id, {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }), False
        if method == "ping":
            return _jsonrpc_result(msg_id, {}), False
        if method == "shutdown":
            self._shutdown_requested = True
            return _jsonrpc_result(msg_id, None), False
        if method == "tools/list":
            return _jsonrpc_result(msg_id, {"tools": self._list_tools()}), False
        if method == "tools/call":
            return self._handle_tools_call(msg_id, params), False
        return _jsonrpc_error(msg_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}"), False

    def _handle_tools_call(self, msg_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, "tools/call requires non-empty string 'name'.")
        raw_args = params.get("arguments")
        if raw_args is None:
            arguments: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            arguments = raw_args
        else:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, "tools/call 'arguments' must be an object.")

        if tool_name == "search_tools":
            if self.mode != "lazy":
                return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, "Tool 'search_tools' is only available in lazy mode.")
            return _jsonrpc_result(msg_id, _mcp_tool_response(self._handle_search_tools(arguments)))

        spec = _TOOL_BY_NAME.get(tool_name)
        if spec is None:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, f"Unknown tool: {tool_name}")
        if self.mode == "lazy" and tool_name not in self._revealed:
            return _jsonrpc_result(msg_id, _mcp_tool_response(_err_obj(
                "TOOL_NOT_REVEALED",
                f"Tool '{tool_name}' is not revealed yet in lazy mode. Call search_tools first with a query matching '{tool_name}' to unlock its schema.",
            )))

        if (err_msg := _validate_required(spec, arguments)) is not None:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, err_msg)
        try:
            cmd, mapped_args = spec.mapper(arguments)
        except ValueError as exc:
            return _jsonrpc_error(msg_id, JSONRPC_INVALID_PARAMS, str(exc))

        mapped_args["policy"] = self.policy
        mapped_args["approve_tools"] = self.approve_tools
        try:
            res = self._dispatch_fn(cmd, mapped_args)
        except Exception as exc:
            _log_err(f"Dispatch error for tool={tool_name} cmd={cmd}: {exc}")
            res = _err_obj("DISPATCH_ERROR", str(exc), uncertain=True)
        if not isinstance(res, dict):
            res = _err_obj("INVALID_DISPATCH_RESULT", f"Dispatcher returned {type(res).__name__} instead of dict.", uncertain=True)
        return _jsonrpc_result(msg_id, _mcp_tool_response(res))


def _read_exact_text_bytes(stream: TextIO, num_bytes: int) -> str:
    """Read exactly ``num_bytes`` UTF-8 bytes from a text stream without overshooting."""
    chunks: list[str] = []
    remaining = num_bytes
    while remaining > 0 and (ch := stream.read(1)):
        chunks.append(ch)
        remaining -= len(ch.encode("utf-8"))
    return "".join(chunks)


def _read_message(stream: Any) -> tuple[str | None, str, str | None]:
    """Read one NDJSON line or Content-Length framed message from ``stream``."""
    while True:
        line = stream.readline()
        if not line:
            return None, "ndjson", None
        is_bytes = isinstance(line, (bytes, bytearray))
        text = line.decode("utf-8", errors="replace") if is_bytes else line
        stripped = text.strip()
        if not stripped:
            continue
        if not stripped.lower().startswith("content-length:"):
            return stripped, "ndjson", None

        headers: dict[str, str] = {}
        key, _, val = text.partition(":")
        headers[key.strip().lower()] = val.strip()
        while True:
            hline = stream.readline()
            if not hline:
                return None, "content-length", "Unexpected EOF while reading headers."
            htext = hline.decode("utf-8", errors="replace") if isinstance(hline, (bytes, bytearray)) else hline
            if not htext.strip():
                break
            if ":" in htext:
                hk, _, hv = htext.partition(":")
                headers[hk.strip().lower()] = hv.strip()
        try:
            content_length = int(headers.get("content-length", ""))
            if content_length < 0:
                raise ValueError("negative content-length")
        except ValueError:
            return "", "content-length", "Invalid Content-Length header."

        if is_bytes:
            buf = bytearray()
            while len(buf) < content_length:
                if not (chunk := stream.read(content_length - len(buf))):
                    return None, "content-length", "Unexpected EOF while reading framed body."
                buf.extend(chunk)
            try:
                return bytes(buf).decode("utf-8"), "content-length", None
            except UnicodeDecodeError as exc:
                return "", "content-length", f"Invalid UTF-8 body: {exc}"

        body = _read_exact_text_bytes(stream, content_length)
        if len(body.encode("utf-8")) < content_length:
            return None, "content-length", "Unexpected EOF while reading framed body."
        return body, "content-length", None


def _write_message(stream: Any, payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    is_bin = isinstance(stream, (io.RawIOBase, io.BufferedIOBase))
    if framing == "content-length":
        body_bytes = encoded.encode("utf-8")
        out = f"Content-Length: {len(body_bytes)}\r\n\r\n".encode("ascii") + body_bytes if is_bin else f"Content-Length: {len(body_bytes)}\r\n\r\n{encoded}"
    else:
        out = (encoded + "\n").encode("utf-8") if is_bin else encoded + "\n"
    stream.write(out)
    stream.flush()


def run_mcp_server(
    mode: str = "full", policy: str = "auto", approve_tools: bool = False,
    dispatch_fn: DispatchFn | None = None, stdin: Any | None = None, stdout: Any | None = None,
) -> int:
    """Run the Agent-Eye MCP JSON-RPC 2.0 loop over stdio streams."""
    server = MCPServer(mode=mode, policy=policy, approve_tools=approve_tools, dispatch_fn=dispatch_fn)
    in_stream = stdin if stdin is not None else getattr(sys.stdin, "buffer", sys.stdin)
    out_stream = stdout if stdout is not None else getattr(sys.stdout, "buffer", sys.stdout)

    while True:
        try:
            raw_body, framing, read_err = _read_message(in_stream)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            _log_err(f"Error reading stdin: {exc}")
            break
        if read_err is not None:
            if raw_body is None:
                _log_err(read_err)
                break
            _write_message(out_stream, _jsonrpc_error(None, JSONRPC_PARSE_ERROR, read_err), framing)
            continue
        if raw_body is None:
            break
        try:
            msg = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            _write_message(out_stream, _jsonrpc_error(None, JSONRPC_PARSE_ERROR, f"Parse error: {exc.msg}"), framing)
            continue
        try:
            response, should_exit = server.handle_message(msg)
        except Exception as exc:
            _log_err(f"Unhandled internal error: {exc}")
            response = _jsonrpc_error(msg.get("id") if isinstance(msg, dict) else None, JSONRPC_INTERNAL_ERROR, f"Internal error: {exc}")
            should_exit = False
        if response is not None:
            try:
                _write_message(out_stream, response, framing)
            except BrokenPipeError:
                break
        if should_exit:
            break
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-eye mcp", description="Run Agent-Eye JSON-RPC 2.0 MCP server over stdio.")
    parser.add_argument("--mode", choices=VALID_MODES, default="full", help="Tool discovery mode: 'full' (24 core tools) or 'lazy' (deferred BM25 search_tools).")
    parser.add_argument("--policy", choices=VALID_POLICIES, default="auto", help="Policy mode passed through to Agent-Eye daemon dispatcher.")
    parser.add_argument("--approve-tools", action="store_true", default=False, help="Pass approve_tools=True through to dispatcher for strict-policy runs.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_mcp_server(mode=args.mode, policy=args.policy, approve_tools=bool(args.approve_tools))
