"""The exchange on the wire (M8-04): an RFC 8693 token exchange whose result isn't an access
token. The same names for the issuer and for the MCP server that calls it."""

from __future__ import annotations

import re
from typing import Final

TOKEN_PATH: Final = "/token"
GRANT_TYPE: Final = "urn:ietf:params:oauth:grant-type:token-exchange"
SUBJECT_TOKEN_TYPE: Final = "urn:ietf:params:oauth:token-type:jwt"
"""RFC 8693: for a token someone else issued, the type says its format."""
CONTEXT_TOKEN_TYPE: Final = "urn:x-mute-guardrails:signed-context:v3"
"""What is asked for and given back. The project owns no domain, hence the ``x-`` name."""
NOT_AN_ACCESS_TOKEN: Final = "N_A"
RUN_HANDLE_PARAMETER: Final = "mute_run_handle"
"""The one parameter that may be added: a run handle. It can only pick among the live runs of
the subject token's own agent."""
RUN_PATH: Final = "/runs"
"""Where an agent's host code starts a run, on the issuer's other listener."""
RUN_START_MEMBERS: Final = frozenset({"end_user"})
"""The one member a run-start body may have (M6-04 step 5): the host's id of the person the run
is for. It is hashed and never kept."""
MAX_RUN_START_BODY_BYTES: Final = 1_024
RUN_HANDLE_PREFIX: Final = "mrh_"
_RUN_HANDLE: Final = re.compile(r"mrh_[A-Za-z0-9_-]{43}")


def is_run_handle(value: object) -> bool:
    return isinstance(value, str) and _RUN_HANDLE.fullmatch(value) is not None


PARAMETERS: Final = frozenset(
    {
        "grant_type",
        "subject_token",
        "subject_token_type",
        "requested_token_type",
        "client_id",
        "client_assertion_type",
        "client_assertion",
    }
)
"""Every parameter an exchange must have, each exactly once. With them it may have
:data:`RUN_HANDLE_PARAMETER`. **None can name a tenant, an agent or a lifetime**, and any other
parameter is refused."""
