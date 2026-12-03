"""The MCP server in front of the guard service (M8-01, docs/m8-01-mcp.md):
``python -m guardrail_engine.mcp_server``, over stdio, behind the ``mcp`` extra.

It is the SDK's remote mode with an MCP front. It holds no provider key, no database credential
and no signing key, and it judges nothing itself. The modules here need no MCP library; only
:mod:`guardrail_engine.mcp_server.adapters.stdio` imports it.
"""
