# Wiring Mute from host code

This is the enforcing pattern for a tool call, through MCP: **the host's code** calls the check
and runs the tool only on an allow. Connect it to a Mute server started with
`--caller host-only`, whose tools are **not** listed to the model.

The result's names below, `is_error` and `structured_content`, are those of the official MCP
Python SDK, version 2.3.0, which this example was run with. On the wire they are `isError` and
`structuredContent`. Check the names for the library and version you use: a wrong name here
holds every call.

```python
import asyncio
import json


class Held(Exception):
    """The step is withheld. `result` is the server's answer, or None if there was none."""

    def __init__(self, result=None):
        super().__init__("held by Mute")
        self.result = result


async def require_allow(mute, name: str, **arguments) -> None:
    """Returns only on an allow. Anything else, including any failure, raises Held."""
    result = None
    try:
        async with asyncio.timeout(10):
            result = await mute.call_tool(name, arguments)
        if result.is_error is False and result.structured_content["decision"] == "allow":
            return
    except Exception:
        pass  # no answer, or one of an unexpected shape: withheld
    raise Held(result)


async def guarded_tool_call(mute, run_tool, tool: str, arguments: dict, history: list) -> str:
    call = json.dumps({"tool": tool, "arguments": arguments})  # serialised once
    await require_allow(mute, "mute_check_tool_call", tool=tool, content=call,
                        conversation=history)
    checked = json.loads(call)["arguments"]
    sent = {"type": "tool_call", "tool": tool, "arguments": json.dumps(checked)}
    output = await run_tool(tool, checked)  # what was checked
    await require_allow(mute, "mute_check_tool_result", content=output,
                        conversation=[*history, sent])
    return output  # on Held, the model never sees the output
```

`mute` is the host's own MCP client, and `run_tool` is the host's: it runs a tool and returns
its output as text.

- Where a host offers hooks before and after a tool, this goes there, **if the hook can stop the
  call**. Check that for the host you use.
- A held step should end the run.
- The host must also check the other three guard points (`input`, `plan`, `output`), hold a
  streamed answer until its text is allowed, and let no path reach a tool around this one.
- Host code in Python doesn't need MCP: the SDK's `connect()` does the same job, with streaming
  windows, the parallel input check and the retry rule.
