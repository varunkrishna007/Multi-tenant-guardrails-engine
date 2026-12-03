"""The exchange (M8-04): an agent's access token in, a short signed context out.

Everything that decides what is signed is read here:

1. the token is verified **by the issuer itself**, whoever presented it;
2. the registry must have the token's client, **enabled**, with **the same tenant, agent and
   caller setting** the token claims: a difference in any of them is refused;
3. the tenant must be **active** in the directory;
4. with a **run handle** (:mod:`~guardrail_engine.issuer.runs`), it must be a live run **of the
   same tenant and agent**, and the agent must still be host-only;
5. the context names that tenant and agent, and the run if there is one, and lives **at most 120
   seconds, no longer than the token and no longer than the run**. For a run begun for an end user
   it is a ``v4`` context carrying the person's **pseudonym** and the time of the end-user key's
   last change (M6-04 step 5).

There is no way to pass a tenant, an agent, a run id or a lifetime in: a handle can only pick
among the token's own agent's runs. If any step fails there is no context.
Logs name the client, tenant, agent and outcome, never a token or a context.
"""

from __future__ import annotations

import hashlib
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Final, Protocol

from guardrail_engine.agent_ids import HOST_ONLY
from guardrail_engine.issuer import wire
from guardrail_engine.issuer.end_users import EndUserKeys
from guardrail_engine.issuer.model import (
    SCOPE,
    AgentClaims,
    AgentRegistration,
    AgentRegistry,
    AgentTokenError,
    AgentTokenVerifier,
    RunStore,
)

logger = logging.getLogger("guardrail_engine.issuer")

MAX_CONTEXT_TTL_S: Final = 120


class ContextSigner(Protocol):
    def issue_for_agent(
        self,
        tenant_id: str,
        agent_id: str,
        *,
        ttl_s: float,
        run: tuple[str, int] | None = None,
        end_user: tuple[str, int] | None = None,
        key_outdated: bool = False,
    ) -> str: ...


class ExchangeRefused(Exception):
    """The token gets no context. ``reason`` is a fixed word, for the log: the caller is told
    only that the subject token can't be used."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"exchange refused: {reason}")


class IssuerUnavailableError(Exception):
    """The registry, the directory or the signer couldn't be used. Nothing was signed."""


@dataclass(frozen=True, slots=True)
class IssuedContext:
    context: str = field(repr=False)
    expires_in: int


def handle_hash(handle: str) -> str:
    """What is kept and logged of a handle. A handle is 256 random bits, so a plain hash does."""
    return hashlib.sha256(handle.encode("ascii")).hexdigest()


async def registered_agent(
    claims: AgentClaims,
    registry: AgentRegistry,
    tenant_is_active: Callable[[str], Awaitable[bool]],
) -> AgentRegistration:
    """The registry and directory checks an access token passes before anything is done with it,
    for the exchange and for starting a run. Raises :class:`ExchangeRefused`."""
    if SCOPE not in claims.scopes:
        raise ExchangeRefused("insufficient_scope")
    registered = await registry.scoped(claims.scope).by_client(claims.client_id)
    if registered is None:
        raise ExchangeRefused("not_registered")
    if not registered.enabled:
        raise ExchangeRefused("disabled")
    for what, ours, theirs in (
        ("tenant", registered.tenant_id, claims.tenant_id),
        ("agent", registered.agent_id, claims.agent_id),
        ("caller", registered.caller, claims.caller),
    ):
        if ours != theirs:
            raise ExchangeRefused(f"{what}_mismatch")
    if await tenant_is_active(claims.tenant_id) is not True:
        raise ExchangeRefused("tenant_not_active")
    return registered


class ContextIssuer:
    def __init__(
        self,
        verifier: AgentTokenVerifier,
        registry: AgentRegistry,
        tenant_is_active: Callable[[str], Awaitable[bool]],
        signer: ContextSigner,
        *,
        max_ttl_s: int = MAX_CONTEXT_TTL_S,
        clock: Callable[[], float] = time.time,
        runs: RunStore | None = None,
        end_users: EndUserKeys | None = None,
    ) -> None:
        """``tenant_is_active`` is the tenant directory's answer, and raises if it can't
        give one. ``runs`` is where started runs are kept; without it no handle is taken.
        ``end_users``: the end-user key; without it a run begun for an end user gets no context
        (``end_user_not_taken``), since the context couldn't say when the pseudonyms began."""
        if not 1 <= max_ttl_s <= MAX_CONTEXT_TTL_S:
            raise ValueError(f"a context lives 1 to {MAX_CONTEXT_TTL_S} seconds")
        self._verifier = verifier
        self._registry = registry
        self._tenant_is_active = tenant_is_active
        self._signer = signer
        self._max_ttl_s = max_ttl_s
        self._clock = clock
        self._runs = runs
        self._end_users = end_users

    async def exchange(self, subject_token: str, run_handle: str | None = None) -> IssuedContext:
        """Raises :class:`ExchangeRefused` or :class:`IssuerUnavailableError`."""
        try:
            claims = await self._verifier.verify(subject_token)
        except AgentTokenError as exc:
            if exc.reason == "jwks_unavailable":  # nothing is known about the token
                logger.warning("exchange unavailable: the agent tokens' keys can't be used")
                raise IssuerUnavailableError() from None
            logger.info("exchange refused: %s", exc.reason)
            raise ExchangeRefused(exc.reason) from None
        try:
            issued = await self._issue(claims, run_handle)
        except ExchangeRefused as exc:
            self._log(claims, f"refused: {exc.reason}")
            raise
        except Exception as exc:
            self._log(claims, f"unavailable ({type(exc).__name__})")
            raise IssuerUnavailableError() from None
        self._log(claims, "issued")
        return issued

    async def _issue(self, claims: AgentClaims, run_handle: str | None) -> IssuedContext:
        registered = await registered_agent(claims, self._registry, self._tenant_is_active)
        run: tuple[str, int] | None = None
        end_user: tuple[str, int] | None = None
        outdated = False
        lives = [self._max_ttl_s, math.floor(claims.expires_at - self._clock())]
        if run_handle is not None:
            if self._runs is None:
                raise ExchangeRefused("runs_not_taken")
            if registered.caller != HOST_ONLY:
                raise ExchangeRefused("run_not_host_only")
            if not wire.is_run_handle(run_handle):
                raise ExchangeRefused("run_unknown")
            # looked up under the token's tenant, so another tenant's handle isn't there
            found = await self._runs.scoped(claims.scope).by_hash(handle_hash(run_handle))
            if found is None:
                raise ExchangeRefused("run_unknown")
            if (found.tenant_id, found.agent_id) != (claims.tenant_id, claims.agent_id):
                raise ExchangeRefused("run_other_agent")
            left = math.floor(found.expires_at - self._clock())
            if left < 1:
                raise ExchangeRefused("run_expired")
            lives.append(left)
            run = (found.run_id, found.started_at)
            if found.end_user is not None:
                if self._end_users is None:
                    raise ExchangeRefused("end_user_not_taken")
                since, outdated = await self._end_users.since_for(found.end_user_key)
                end_user = (found.end_user, since)
        ttl = min(lives)
        if ttl < 1:
            raise ExchangeRefused("expiring")
        context = self._signer.issue_for_agent(
            claims.tenant_id,
            claims.agent_id,
            ttl_s=ttl,
            run=run,
            end_user=end_user,
            key_outdated=outdated,
        )
        return IssuedContext(context, ttl)

    @staticmethod
    def _log(claims: AgentClaims, outcome: str) -> None:
        logger.info(
            "exchange for client %s, tenant %s, agent %s: %s",
            claims.client_id,
            claims.tenant_id,
            claims.agent_id,
            outcome,
        )


__all__ = [
    "MAX_CONTEXT_TTL_S",
    "ContextIssuer",
    "ExchangeRefused",
    "IssuedContext",
    "IssuerUnavailableError",
    "handle_hash",
    "registered_agent",
]
