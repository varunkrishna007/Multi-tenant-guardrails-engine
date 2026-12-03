"""``python -m guardrail_engine.mcp_server.serve_http``: the MCP server over Streamable HTTP
(M8-04), one copy for local tests.

The server's wiring imports the MCP library, so it lives in ``adapters/``; this module starts it
by name instead of importing it.
"""

import runpy

runpy.run_module("guardrail_engine.mcp_server.adapters.http", run_name="__main__", alter_sys=True)
