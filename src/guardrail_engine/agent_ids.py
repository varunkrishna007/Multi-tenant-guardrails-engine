"""The one agent id rule, and the run id rule (M8-04).

A tenant is an enterprise customer with many agents. An agent id is ``ag_`` then 1-32 lowercase
letters or digits. Ids are platform-generated (:func:`new_agent_id`) when an agent is
registered, never chosen by an agent. An agent is named only by a verified signed context.
"""

from __future__ import annotations

import re
import secrets

HOST_ONLY, MODEL = "host-only", "model"
CALLERS = (HOST_ONLY, MODEL)
"""Who calls the MCP tools on an agent's behalf (M8-01, M8-04). ``host-only`` means they
**aren't listed to a model**. It is the registering administrator's declaration."""
AGENT_ID_PATTERN = re.compile(r"ag_[0-9a-z]{1,32}")
"""Use with ``fullmatch``."""
RUN_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
"""Use with ``fullmatch``. A run id is opaque; the issuer that starts a run makes it."""

_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"
GENERATED_ID_CHARS = 16


def is_valid_agent_id(value: object) -> bool:
    return isinstance(value, str) and AGENT_ID_PATTERN.fullmatch(value) is not None


def new_agent_id() -> str:
    """A fresh id: ``ag_`` plus 16 random base-36 characters."""
    return "ag_" + "".join(secrets.choice(_BASE36) for _ in range(GENERATED_ID_CHARS))
