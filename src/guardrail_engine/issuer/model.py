"""The context issuer's values and ports (M8-04)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final, Protocol

from guardrail_engine.agent_ids import CALLERS, is_valid_agent_id
from guardrail_engine.tenant_ids import is_valid_tenant_id
from guardrail_engine.tenant_scope import TenantScope

SCOPE: Final = "mute:check"
"""The one scope an agent's token needs."""
MAX_CLIENT_ID_CHARS: Final = 256


def is_valid_client_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_CLIENT_ID_CHARS
        and value.isascii()
        and value.isprintable()
        and " " not in value
    )


@dataclass(frozen=True, slots=True)
class AgentClaims:
    """What a verified agent access token says. Built by a token verifier after the signature
    and every claim checked; ``scope`` is the tenant as the stores accept it."""

    tenant_id: str
    agent_id: str
    client_id: str
    caller: str
    scopes: frozenset[str]
    expires_at: float
    scope: TenantScope = field(repr=False)


class AgentTokenError(Exception):
    """The token did not verify. ``reason`` is a fixed word; it never holds the token."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"agent token rejected: {reason}")


class AgentTokenVerifier(Protocol):
    async def verify(self, token: str) -> AgentClaims:
        """The claims, or :class:`AgentTokenError`. **Checking the scope is the caller's**: a
        resource server answers a missing scope differently from a bad token."""
        ...


@dataclass(frozen=True, slots=True)
class AgentRegistration:
    """One agent's OAuth client, as the issuer's registry holds it: identifiers and settings
    only."""

    tenant_id: str
    agent_id: str
    client_id: str
    caller: str
    enabled: bool = True

    def __post_init__(self) -> None:
        if not is_valid_tenant_id(self.tenant_id):
            raise ValueError("not a tenant id")
        if not is_valid_agent_id(self.agent_id):
            raise ValueError("not an agent id")
        if not is_valid_client_id(self.client_id):
            raise ValueError("a client id is 1 to 256 printable ASCII characters with no space")
        if self.caller not in CALLERS:
            raise ValueError("the caller setting is host-only or model")
        if not isinstance(self.enabled, bool):
            raise ValueError("enabled is true or false")


@dataclass(frozen=True, slots=True)
class AgentRun:
    """A run an agent's host code started. Identifiers and times only; the handle itself is
    never kept."""

    tenant_id: str
    agent_id: str
    run_id: str
    started_at: int
    """Unix seconds. Signed into every context of the run, exactly as noted here."""
    expires_at: int
    end_user: str | None = None
    """The pseudonym of the end user the run was started for (M6-04 step 5): 32 hex characters, a
    keyed hash. **Never the person's id**, which the issuer never keeps."""
    end_user_key: str | None = None
    """The check (8 hex characters) of the end-user key the pseudonym was made under: both or
    neither of this and ``end_user``. With it a context says which key a pseudonym is of."""


class AgentNotAdmittedError(Exception):
    """The agent was cut off, or isn't host-only, by the time its run was to be kept."""


class TooManyRunsError(Exception):
    """The agent, or its tenant, already has as many live runs as it may. A live run is never
    dropped to make room."""


class ScopedRunStore(Protocol):
    """One tenant's runs, found only by the hash of their handle."""

    async def add(
        self,
        handle_hash: str,
        run: AgentRun,
        *,
        now: int,
        max_per_agent: int,
        max_per_tenant: int,
    ) -> None:
        """Keep a new run, **counting and adding as one step**, so that calls at once can't
        pass a limit between them. Runs of the tenant that have expired by ``now`` don't count,
        and may be removed. Raises :class:`TooManyRunsError`.

        **In the same step the agent must still be let in and host-only**, else
        :class:`AgentNotAdmittedError`: an agent that is cut off has its runs ended, and no
        start may add one after that."""
        ...

    async def by_hash(self, handle_hash: str) -> AgentRun | None:
        """The run, live or not: the caller judges its expiry."""
        ...


class RunStore(Protocol):
    def scoped(self, scope: TenantScope) -> ScopedRunStore: ...


class KeyEpochStore(Protocol):
    """The one row that says **since when the end-user key in use has been in use** (M6-04 step
    5, docs/m6-04-end-user.md). It is the platform's, not a tenant's, and holds no person, tenant
    or key: a short check of the key and a time."""

    async def epoch(self, key_check: str, now: int) -> tuple[int, str]:
        """Read the row, and **in the same step** write what it should say for the key with this
        check. Returns ``(since, outcome)``: ``created`` (no row: ``since`` is 0, there was no
        earlier key), ``same`` (the row has this key: its ``since``) or ``changed`` (the row had
        another key: it now has this one, ``since`` is ``now``). A rollback to an older key is a
        change."""
        ...

    async def current(self) -> tuple[str, int] | None:
        """``(key check, since)`` as the row says, **writing nothing**; None if there is no row.
        What an exchange reads: only a run start, which makes a pseudonym, writes the row."""
        ...


class AgentExistsError(Exception):
    """The agent id, or the client id (in any tenant), is already registered."""


class ScopedAgentRegistry(Protocol):
    """One tenant's agents, **as the issuer reads them**. Nothing here writes: agents are
    registered, enabled and disabled through the registrar's store
    (:class:`~guardrail_engine.registrar.model.ScopedRegistrarStore`), which writes each
    change's class A event with it."""

    async def by_client(self, client_id: str) -> AgentRegistration | None: ...

    async def get(self, agent_id: str) -> AgentRegistration | None: ...


class AgentRegistry(Protocol):
    def scoped(self, scope: TenantScope) -> ScopedAgentRegistry: ...
