"""Pure-stdlib JSON-RPC 2.0 MCP server facade for Agent-Eye v3.0.0.

Implementation lives in ``scripts.mcp`` (``tools.py``, ``bm25.py``, ``server.py``).
"""

from __future__ import annotations

import scripts.mcp as _mcp
from scripts.mcp import (  # noqa: F401
    CORE_TOOL_SPECS, DEFAULT_PROTOCOL_VERSION, JSONRPC_INTERNAL_ERROR, JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST, JSONRPC_METHOD_NOT_FOUND, JSONRPC_PARSE_ERROR, LAZY_CORE_TOOLS,
    SEARCH_TOOLS_SPEC, SERVER_NAME, SERVER_VERSION, SUPPORTED_PROTOCOL_VERSIONS, VALID_MODES,
    VALID_POLICIES, DispatchFn, MCPServer, MapperFn, ToolSpec, _BM25Index, _GLOBAL_BM25,
    build_parser, get_tool_definitions, main, map_tool_to_daemon, run_mcp_server,
)

__all__ = list(_mcp.__all__)

if __name__ == "__main__":
    raise SystemExit(main())
