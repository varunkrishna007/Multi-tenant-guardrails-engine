"""The context issuer (M8-04, docs/m8-04-mcp-http-design.md): the one place that turns an
agent's access token into a signed context.

**It holds the context signing key, so it is the thing to protect.** The MCP server never tells
it which tenant or agent: it verifies the agent's token itself, matches it against its own
registry, checks that the tenant is active, and signs what it read.

:mod:`~guardrail_engine.issuer.service` is the exchange, :mod:`~guardrail_engine.issuer.model`
its values and ports. The token checks, the database and HTTP are adapters.
"""
