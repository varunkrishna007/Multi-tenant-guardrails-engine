"""Starting a run (M8-04 step 6, docs/m8-04-run-start.md): an agent's **host code** asks the
context issuer, and gets back an opaque handle tied to that agent.

**Nothing reads a run yet.** A run's id and start are signed into the contexts of the calls that
carry its handle, and until M6-04's run store exists no check looks at them.

1. The token's **only** audience is the issuer's run-start URI. It is not the token the agent
   sends to the MCP server, and **a token that names the MCP server, alone or with others, is
   refused**: the MCP server sees every agent's tokens, so with such a token it could start runs.
2. The registry and tenant checks are the exchange's, and **the agent must be host-only**: a
   handle only travels in ``_meta``, which a ``model`` agent's calls may not use.
3. The issuer makes the run id and notes the start. It returns a random **handle** and keeps only
   its hash, with the tenant, agent, run id, start and expiry. **With an ``end_user``** (M6-04
   step 5) it also keeps the person's pseudonym, a keyed hash; the id itself is never kept.

A handle is logged only as its hash.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Final, Protocol

from guardrail_engine.agent_ids import HOST_ONLY
from guardrail_engine.client_window import ClientWindow
from guardrail_engine.issuer import wire
from guardrail_engine.issuer.end_users import EndUserKeys
from guardrail_engine.issuer.model import (
    AgentClaims,
    AgentNotAdmittedError,
    AgentRegistry,
    AgentRun,
    AgentTokenError,
    AgentTokenVerifier,
    RunStore,
    TooManyRunsError,
)
from guardrail_engine.issuer.service import (
    ExchangeRefused,
    IssuerUnavailableError,
    handle_hash,
    registered_agent,
)

logger = logging.getLogger("guardrail_engine.issuer")

DEFAULT_RUN_LIFETIME_S: Final = 86_400
MIN_RUN_LIFETIME_S: Final = 60
MAX_RUN_LIFETIME_S: Final = 7 * 86_400
DEFAULT_MAX_RUNS_PER_AGENT: Final = 5_000
DEFAULT_MAX_RUNS_PER_TENANT: Final = 10_000
"""Live runs. A run counts for its whole lifetime, so these cover all the runs started in that
time."""
DEFAULT_STARTS_PER_MINUTE: Final = 60
"""Starts for each agent in a minute, on each copy. It slows a runaway loop; it doesn't bound
a day (docs/m8-04-run-start.md, limits)."""


class TooManyStartsError(Exception):
    """This copy has started as many runs for the agent as it does in a minute."""


class EndUserNotTakenError(Exception):
    """The request names an end user and this issuer holds no end-user key: nothing is started."""


class RunStartVerifier(AgentTokenVerifier, Protocol):
    audience: str


class RunStartRefused(Exception):
    """The token starts no run. ``reason`` is a fixed word, for the log: the caller is told only
    that the token can't be used."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"run start refused: {reason}")


@dataclass(frozen=True, slots=True)
class StartedRun:
    handle: str = field(repr=False)
    expires_in: int


def new_handle() -> str:
    return wire.RUN_HANDLE_PREFIX + secrets.token_urlsafe(32)


def new_run_id() -> str:
    return "run_" + secrets.token_hex(16)


class RunStarter:
    def __init__(
        self,
        verifier: RunStartVerifier,
        registry: AgentRegistry,
        tenant_is_active: Callable[[str], Awaitable[bool]],
        runs: RunStore,
        *,
        mcp_resource: str,
        lifetime_s: int = DEFAULT_RUN_LIFETIME_S,
        max_per_agent: int = DEFAULT_MAX_RUNS_PER_AGENT,
        max_per_tenant: int = DEFAULT_MAX_RUNS_PER_TENANT,
        starts_per_minute: int = DEFAULT_STARTS_PER_MINUTE,
        clock: Callable[[], float] = time.time,
        rate_clock: Callable[[], float] = time.monotonic,
        end_users: EndUserKeys | None = None,
    ) -> None:
        """``verifier`` takes tokens whose only audience is the **run-start URI**.
        ``mcp_resource`` is the MCP server's URL, and the two must differ: it is asked for so
        that a verifier set to the MCP server's audience stops the start. ``end_users``: the
        end-user key, so that a run may be begun for a person."""
        if not mcp_resource or verifier.audience.rstrip("/") == mcp_resource.rstrip("/"):
            raise ValueError(
                "the run-start audience must not be the MCP server's URL: with its tokens the "
                "MCP server could start runs"
            )
        if not MIN_RUN_LIFETIME_S <= lifetime_s <= MAX_RUN_LIFETIME_S:
            raise ValueError(f"a run lives {MIN_RUN_LIFETIME_S} to {MAX_RUN_LIFETIME_S} seconds")
        if not 1 <= max_per_agent <= max_per_tenant:
            raise ValueError("1 <= max_per_agent <= max_per_tenant")
        self._verifier = verifier
        self._registry = registry
        self._tenant_is_active = tenant_is_active
        self._runs = runs
        self._lifetime_s = lifetime_s
        self._max_per_agent = max_per_agent
        self._max_per_tenant = max_per_tenant
        self._clock = clock
        self._starts = ClientWindow(starts_per_minute, clock=rate_clock)
        self._end_users = end_users

    @property
    def takes_end_users(self) -> bool:
        return self._end_users is not None

    async def start(self, token: str, end_user: str | None = None) -> StartedRun:
        """Raises :class:`RunStartRefused`, :class:`TooManyStartsError`,
        :class:`~guardrail_engine.issuer.model.TooManyRunsError`,
        :class:`~guardrail_engine.issuer.service.IssuerUnavailableError` or, for an ``end_user``
        this issuer can't take, :class:`EndUserNotTakenError`. ``end_user`` is the host's id of
        the person: **it is hashed here and never kept, logged or signed**."""
        if end_user is not None and self._end_users is None:
            raise EndUserNotTakenError()
        try:
            claims = await self._verifier.verify(token)
        except AgentTokenError as exc:
            if exc.reason == "jwks_unavailable":  # nothing is known about the token
                logger.warning("run start unavailable: the agent tokens' keys can't be used")
                raise IssuerUnavailableError() from None
            logger.info("run start refused: %s", exc.reason)
            raise RunStartRefused(exc.reason) from None
        # after the signature, so nobody else spends an agent's starts; before the registry,
        # so a loop is stopped before it costs anything behind this copy
        if not self._starts.take(claims.tenant_id, claims.client_id):
            self._log(claims, "refused: too many starts in a minute")
            raise TooManyStartsError()
        try:
            return await self._start(claims, end_user)
        except ExchangeRefused as exc:
            self._log(claims, f"refused: {exc.reason}")
            raise RunStartRefused(exc.reason) from None
        except TooManyRunsError:
            self._log(claims, "refused: too many live runs")
            raise
        except AgentNotAdmittedError:  # cut off while this start was under way
            self._log(claims, "refused: disabled")
            raise RunStartRefused("disabled") from None
        except Exception as exc:
            self._log(claims, f"unavailable ({type(exc).__name__})")
            raise IssuerUnavailableError() from None

    async def _start(self, claims: AgentClaims, end_user: str | None) -> StartedRun:
        registered = await registered_agent(claims, self._registry, self._tenant_is_active)
        if registered.caller != HOST_ONLY:
            raise ExchangeRefused("run_not_host_only")
        now = self._clock()
        if claims.expires_at <= now:
            raise ExchangeRefused("expiring")
        if end_user is not None and self._end_users is not None:
            await self._end_users.begin()  # the row has this key before a pseudonym of it exists
        handle = new_handle()
        run = AgentRun(
            claims.tenant_id,
            claims.agent_id,
            new_run_id(),
            int(now),
            int(now) + self._lifetime_s,
            None
            if end_user is None or self._end_users is None
            else self._end_users.pseudonym(claims.tenant_id, end_user),
            None if end_user is None or self._end_users is None else self._end_users.key_check,
        )
        await self._runs.scoped(claims.scope).add(
            handle_hash(handle),
            run,
            now=int(now),
            max_per_agent=self._max_per_agent,
            max_per_tenant=self._max_per_tenant,
        )
        self._log(claims, f"started {run.run_id}, handle sha256 {handle_hash(handle)}")
        return StartedRun(handle, self._lifetime_s)

    @staticmethod
    def _log(claims: AgentClaims, outcome: str) -> None:
        logger.info(
            "run start for client %s, tenant %s, agent %s: %s",
            claims.client_id,
            claims.tenant_id,
            claims.agent_id,
            outcome,
        )


__all__ = [
    "DEFAULT_MAX_RUNS_PER_AGENT",
    "DEFAULT_MAX_RUNS_PER_TENANT",
    "DEFAULT_RUN_LIFETIME_S",
    "DEFAULT_STARTS_PER_MINUTE",
    "MAX_RUN_LIFETIME_S",
    "MIN_RUN_LIFETIME_S",
    "EndUserNotTakenError",
    "RunStartRefused",
    "RunStartVerifier",
    "RunStarter",
    "StartedRun",
    "TooManyStartsError",
]
