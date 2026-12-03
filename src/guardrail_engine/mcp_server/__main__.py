"""``python -m guardrail_engine.mcp_server``: the MCP server over stdio (M8-01).

The server's wiring imports the MCP library and the remote client, so it lives in
``adapters/``; this module starts it by name instead of importing it.
"""

import runpy

runpy.run_module("guardrail_engine.mcp_server.adapters.stdio", run_name="__main__", alter_sys=True)
