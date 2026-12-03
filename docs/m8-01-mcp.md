# M8-01 · Mute over MCP (as built)

An MCP server in front of the [guard service](m7-10-guard-service.md), over **stdio**, with five
tools and a "using Mute" skill. It was built to the [design note](m8-01-mcp-design.md). **It has
been tested offline only**: a real server process, the MCP Python SDK's client, and a guard
service with the fake model. It has made no provider call, and no third-party MCP host has been
tried.

**Tools that a model calls only advise.** The model can skip a check, check other text than it
uses, or ignore the answer, and it reads a user's message or a tool's output **before** it can
ask. Only host code that calls the checks itself enforces anything.

## Run it

```sh
uv sync --extra mcp
uv run --extra mcp python -m guardrail_engine.mcp_server \
    --caller host-only \
    --guard-url http://127.0.0.1:8080 \
    --context-file /run/agent/mute-context
```

| Option | Meaning |
|---|---|
| `--caller host-only\|model` | **required, no default.** `host-only`: this server's tools **aren't listed to a model**. `model`: they are |
| `--guard-url` | the guard service: `https`, or `http` to a loopback address. No user, password, query or fragment |
| `--context-file` | holds the signed tenant context; read again for every call |
| `--max-in-flight`, `--max-per-minute` | the server's own limits: 8 and 120. Per process, which over stdio is one client |
| `--max-request-bytes` | 4 MiB, the service's default body limit. Set it to match the service |

- It uses `connect()`, so it **refuses to start if its environment holds a provider key or a
  database DSN**. A host should give it a clean environment. It holds no signing key.
- **Over plain `http` it ignores the environment's proxy settings.** With `HTTP_PROXY` set and
  no exemption for loopback, an HTTP client would send the signed context to the proxy,
  unencrypted. Over `https` the usual proxy and certificate settings apply.

The `mcp` extra pins `mcp==2.3.0`, the official MCP Python SDK (MIT), and `uv.lock` pins what it
needs. It was the newest release when added, and its 2.x line supports the
[2026-07-28 revision](https://modelcontextprotocol.io/specification/2026-07-28) and still serves
clients that open with the older handshake. Tests run both: 2026-07-28 and 2025-11-25. The base
install and the `service` extra resolve as before.

## Ready for another transport

The tools, the refusal rules, the limits and the skill don't depend on stdio. `build_server`
(`mcp_server/adapters/server.py`) opens no transport, and takes from whatever runs it, **for
each request**:

- **where the signed context comes from** (over stdio, the file below),
- **which limiter counts it** (over stdio, one for the process), and
- **who its caller is declared to be** (over stdio, the one value of `--caller`).

**An HTTP server uses these three** ([M8-04, as built](m8-04-mcp-http.md)): one copy, for local
tests only. A hosted service isn't built.

## The context file

The integrator's context issuer writes it and replaces it before the context expires. It must
be a regular file, **owned by the user running the server, owner-only, not a symbolic link**,
with at most 4,096 characters (one final newline aside). A file that fails this, or is missing,
isn't read: an empty context is sent, and the service answers `forbidden` (`context_invalid`),
as it does for a stale or malformed one. The content still goes to the guard service with that
request. One server process serves one file, so one tenant.

**Replace the file atomically:** write the new context to a temporary file with mode 0600 in the
same directory, then rename it over the old one. A file rewritten in place can be read
half-written, which gives a spurious `forbidden`.

**Whoever can read the file can run checks as that tenant** until the context expires. Keep it
out of the agent's reach.

## The tools

`mute_check_input`, `mute_check_plan`, `mute_check_tool_call`, `mute_check_tool_result`,
`mute_check_output`.

| Argument | Tools | |
|---|---|---|
| `content` (text, required) | all | exactly what will be used, as one string. It reaches the engine unchanged. (MCP messages are UTF-8: the SDK replaces bytes that aren't) |
| `tool` (text, required) | `mute_check_tool_call` | the tool the runtime will run |
| `conversation` (list) | all | earlier turns, the plan, tool calls and results, as the [wire](m7-10-guard-service.md#the-wire) types them |

**Any other argument is refused**, so no argument can name a tenant.

**`_meta` keys**, taken only by a `host-only` server:

| Key | |
|---|---|
| `mute-guardrails/conversation_id` | in a staged rollout it picks the policy version that decides. Without it none is sent, and the active version decides |
| `mute-guardrails/request_id` | at most 128 printable ASCII characters. Without it the server makes one |
| `mute-guardrails/typed_by_user` | `true`, on `mute_check_input` only: the content is **what the user typed** and nothing else, so that a payee in it counts as named in the run ([M6-04 step 4](m6-04-payee-named.md)). Never for an upload, a memory or retrieved history. Believed only for a run |
| `mute-guardrails/run` | **over HTTP only** ([M8-04 run start](m8-04-run-start.md)): a run handle, for the context issuer. **The stdio server refuses it.** A run matters under [limits over a run](m6-04-run-store.md) |

- **As `model`, a call carrying any `mute-guardrails/` key is refused**, and nothing is sent.
- As `host-only`, any other `mute-guardrails/` key is refused too, and so is `typed_by_user`
  on any check but `mute_check_input`, or with a value other than `true`.
- **The setting is the operator's declaration, and the server can't check it.** Whether a
  model's tool call can reach `_meta` depends on the host. If a `host-only` server's tools are
  listed to a model, and the host lets the model write `_meta`, the model can set these.

## Results

`structuredContent`, and the same again as JSON text: `decision`, `reason`, `request_id`,
`guard_point`, `fired`, `retryable`, `capacity_limited`, `degraded`, `released`, and, when they
have a value, `failure_reason`, `retry_after_ms` and `user_message`. **A member with no value is
left out**, because the SDK drops nulls on the way. No scores or thresholds.

**`isError` is true for every result but `allow`.** Host code requires both: release only if
`isError` is false and `decision` is `allow`.

| What happened | What the caller gets |
|---|---|
| A verdict, including an unreachable service (`model_failure`, `guard_unreachable`, retryable) | the result above |
| A bad or unknown argument or `_meta` key, too large a request, over the server's limits | `isError`, a short text, **no** structured result. Nothing was sent |
| An unknown tool | an MCP protocol error |
| No usable context | `forbidden`, `context_invalid` |
| A `v2` file, once the tenant's policy has [agent profiles](m8-06-agent-profiles.md#3-who-is-judged-how) | on every check, `block` with reason `deterministic`, not retryable, and nothing in `fired`. **Not** `forbidden`. The decision record names the rule, `agent__missing`. The file has to hold a `v3` context |

- **`escalate` comes back at once**, withheld. Nothing tells the caller later how it was
  resolved, and nothing releases the step.
- **No retries.** A caller may retry once, with the same content, if `retryable` is true.
- **Time:** the server waits the guard point's cap plus 250 ms. A client should allow about 10 s
  and treat its own timeout as withheld.
- **Cancelling a call** cancels the server's request, and the service cancels the check.
- **Logs** go to standard error. They hold no content and no context: the server's own messages
  name a problem or an error's type, and a library's message is replaced by its logger's name.
  The SDK's default tracing middleware is removed, because it can put an exception's text on a
  span. Standard output carries only MCP.
- The size limit applies to the request to the guard service. The SDK reads a whole MCP message
  before the server sees it.

## The skill

Served through the MCP skills extension, `io.modelcontextprotocol/skills`
([SEP-2640](https://modelcontextprotocol.io/seps/2640-skills-extension), final), built from the
[extension's specification](https://github.com/modelcontextprotocol/ext-skills) as read on
30 November 2026. Its repository calls the extension **Beta**.

- The server declares `resources` and the extension, with no `directoryRead`. It answers
  `skills/list` and `skills/get`, and serves `skill://using-mute/SKILL.md` and
  `skill://using-mute/references/wiring.md` through `resources/read`.
- The skill's entry lists both files with their sizes and SHA-256 digests. They come from the
  same server as the files: a match shows that the two agree, not that either can be trusted.
- The files are fixed in the package: markdown only, no scripts, hooks or `allowed-tools`.
- **A client on the older handshake revision doesn't see the extension**, which that revision
  has no field for. It can still read both files as resources, and the server's `instructions`
  name the skill.
- **Don't assume a host loads it**, and **a skill controls nothing**: the model decides whether
  to follow it.

## Wiring from host code

The enforcing pattern is in
[`wiring.md`](../src/guardrail_engine/mcp_server/skills/using-mute/references/wiring.md), served
with the skill. A test runs that file's code, as served, against the server.

**It differs from the design note's illustration in one way that matters:** the Python SDK names
the result's fields `is_error` and `structured_content`. With this SDK the illustrative
`isError` would fail on every answer, and the example would hold every call.

## What it can't do

As the [design note](m8-01-mcp-design.md#what-it-cant-do) says. In short: it can't make a model
or a host call it, know that what it checked is what ran, protect a model from text the model
has already read, tell who is calling, or check that a `host-only` server really is one.

Not built: the typed-by-user mark, a release path for escalations, and the gateway (M8-03).
Streamable HTTP is a separate front ([M8-04](m8-04-mcp-http.md)).

## Tests

`tests/mcp_server/test_m8_01_core.py` runs without the extra. `test_m8_01_stdio.py` needs it and
is skipped without it:

```sh
uv run --extra service --extra mcp pytest tests/mcp_server
```

It covers starting and refusing to start, both protocol eras, every refusal, both caller
settings, the context file replaced between calls, `escalate`, an unreachable and a failing
service, the limits, cancellation, standard output and logs, the proxy case, the server with no
transport, the skill and its digests, and the wiring example.
