"""A tenant's administrators registering and cutting off their agents (M8-04 step 5,
docs/m8-04-onboarding.md).

Like every service here, each method takes the :class:`AuthzDecision` the authorizer returned and
uses only ``decision.scope`` as the tenant: **nothing a caller sends names a tenant**, and nothing
sent chooses an agent id, a client id or a claim. An administrator gives a name, a public key and
the caller setting.

**The second person.** Where the tenant's publishes need two people (M5-02), everything that gives
a **host-only** agent a way in waits for a second one: registering it, changing a ``model`` agent
into one, adding a key to one, and enabling a disabled one. Cutting off, removing a key and
changing a host-only agent into a ``model`` one apply at once. The second person is another human
administrator of the tenant: not who asked, not a platform operator, not a service account.

**An agent with a loosening** (M8-06). Whoever holds an agent's key gets its profile. So where
publishes need two people, **adding a key to, or enabling, an agent that any stored version of
the tenant gives a loosening waits for the second one, whatever its caller setting.** The store
reads the versions, and asks again whether the tenant needs two, in the write's own step, under
the lock a publish takes. **Where the registry can't read the versions under that lock** (it
isn't the policy store's database, or this service wasn't given the lifecycle store), **every
agent's keys wait** where publishes need two.

**What is approved is what was read.** The approval names the agent, the caller setting it would
have and **every key that may then work for it**, not only a new one: otherwise an administrator
could add a key of their own to a ``model`` agent, which needs nobody, and have a colleague
approve making it host-only without ever seeing that key. **Any change to the agent since the
request makes it stale**, a removed key included.

**Order.** The registry is written first, with its class A event; then the authorization server is
told the client's whole state; then, if the change lets the agent in, the registry marks it
enabled, which is what the issuer reads. So a failure at any step leaves nothing that gets a
context that wasn't approved, and sending the request again finishes it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final

from guardrail_engine.admin.approvals import (
    ApprovalPosition,
    InvalidApprovalQueryError,
    OperatorApprovalError,
    SelfApprovalError,
    ServiceAccountApprovalError,
    ServiceAccountRequestError,
    approval_required,
    decode_approval_cursor,
    encode_approval_cursor,
    parse_list_limit,
)
from guardrail_engine.admin.service import (
    DecisionError,
    DraftError,
    DraftInvalidError,
    DraftServiceError,
    TenantUnavailableError,
    _convert,
    _scope_of,
)
from guardrail_engine.agent_ids import CALLERS, HOST_ONLY, is_valid_agent_id, new_agent_id
from guardrail_engine.authz.authorizer import AuthzDecision
from guardrail_engine.authz.model import Principal
from guardrail_engine.guard.tenants import TenantDirectory
from guardrail_engine.issuer.model import AgentRegistration
from guardrail_engine.policy.json_document import parse_json_text
from guardrail_engine.registrar.keys import (
    PublicKey,
    PublicKeyError,
    is_thumbprint,
    parse_public_key,
)
from guardrail_engine.registrar.model import (
    CHANGE_ID_PATTERN,
    CHANGE_TTL,
    EVENT_APPROVED,
    EVENT_CALLER_CHANGED,
    EVENT_CANCELLED,
    EVENT_DISABLED,
    EVENT_ENABLE_ASKED,
    EVENT_EXPIRED,
    EVENT_KEY_ADDED,
    EVENT_KEY_REMOVED,
    EVENT_REGISTERED,
    EVENT_REQUESTED,
    KIND_ADD_KEY,
    KIND_ENABLE,
    KIND_REGISTER,
    KIND_SET_CALLER,
    MAX_AGENTS_PER_TENANT,
    MAX_KEYS,
    MAX_OPEN_CHANGES,
    STATUS_CANCELLED,
    STATUS_EXPIRED,
    STATUS_PENDING,
    STATUSES,
    AgentChange,
    AgentEvent,
    AgentRecord,
    ChangeNotPendingError,
    ClientAuthority,
    LimitReachedError,
    ListedKey,
    RegistrarStore,
    ScopedRegistrarStore,
    SecondPerson,
    SecondPersonNeededError,
    StaleAgentError,
)
from guardrail_engine.tenant_scope import TenantScope

logger = logging.getLogger(__name__)

_BASE = "/v1/tenants/{tid}/guardrails"
LIST = ("GET", f"{_BASE}/agents")
READ = ("GET", f"{_BASE}/agents/{{agent_id}}")
REGISTER = ("POST", f"{_BASE}/agents")
ENABLE = ("POST", f"{_BASE}/agents/{{agent_id}}/enable")
DISABLE = ("POST", f"{_BASE}/agents/{{agent_id}}/disable")
SYNC = ("POST", f"{_BASE}/agents/{{agent_id}}/sync")
SET_CALLER = ("PUT", f"{_BASE}/agents/{{agent_id}}/caller")
ADD_KEY = ("POST", f"{_BASE}/agents/{{agent_id}}/keys")
REMOVE_KEY = ("DELETE", f"{_BASE}/agents/{{agent_id}}/keys/{{thumbprint}}")
LIST_CHANGES = ("GET", f"{_BASE}/agent-changes")
APPROVE = ("POST", f"{_BASE}/agent-changes/{{id}}/approve")
CANCEL = ("POST", f"{_BASE}/agent-changes/{{id}}/cancel")

MAX_BODY_BYTES: Final = 8 * 1024
MAX_NAME_CHARS: Final = 80
CLIENT_ID_PREFIX: Final = "mute-"
AUTHORITY_TIMEOUT_S: Final = 10.0
DIRECTORY_TIMEOUT_S: Final = 2.0
"""How long the read of the tenant inside a registry write may take. The write holds a
connection and the tenant's lock, so it never waits on another connection for long."""
_ATTEMPTS: Final = 5


class AgentUnknownError(DraftServiceError):
    """The tenant has no such agent (HTTP 404 ``agent_not_found``)."""


class KeyUnknownError(DraftServiceError):
    """The agent lists no such key (HTTP 404 ``key_not_found``)."""


class ChangeUnknownError(DraftServiceError):
    """The tenant has no such change (HTTP 404 ``change_not_found``)."""


class ChangeClosedError(DraftServiceError):
    """The change isn't pending (HTTP 409 ``change_not_pending``)."""


class ChangeExpiredError(DraftServiceError):
    """It waited more than 72 hours (HTTP 409 ``change_expired``)."""


class ChangeStaleError(DraftServiceError):
    """The agent has changed since this was asked (HTTP 409 ``change_stale``). Ask again."""


class ApprovalMismatchError(DraftServiceError):
    """What the approval names isn't what the request holds (HTTP 409 ``approval_mismatch``)."""


class AgentLimitError(DraftServiceError):
    """Too many agents, keys or open changes (HTTP 409 ``agent_limit``). The message says
    which."""


class AgentBusyError(DraftServiceError):
    """The agent kept changing while this was made (HTTP 409 ``agent_busy``). Read it again."""


class AuthorityUnavailableError(DraftServiceError):
    """The authorization server didn't answer (HTTP 502 ``authorization_server_unavailable``).
    **The change is recorded and isn't complete:** an agent it lets in stays out. Send it again,
    or ``sync`` the agent."""

    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id
        super().__init__(agent_id)


@dataclass(frozen=True, slots=True)
class ChangePage:
    items: tuple[AgentChange, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class Outcome:
    """Exactly one of these: the agent, changed; or the change now waiting for a second
    person."""

    agent: AgentRecord | None = None
    change: AgentChange | None = None


_CURSOR_ID: Final = re.compile(CHANGE_ID_PATTERN)


def new_change_id() -> str:
    return "agc_" + secrets.token_hex(12)


def _bad(code: str, path: str, message: str) -> DraftInvalidError:
    return DraftInvalidError([DraftError(code, path, message)])


def parse_body(body: bytes, fields: tuple[str, ...]) -> dict[str, Any]:
    """A JSON object with exactly ``fields``."""
    if len(body) > MAX_BODY_BYTES:
        raise _bad("agent.too_large", "$", f"at most {MAX_BODY_BYTES} bytes")
    doc, problems = parse_json_text(body)
    if problems:
        raise DraftInvalidError(_convert(problems))
    if not isinstance(doc, dict):
        raise _bad("agent.not_object", "$", "the request is an object")
    errors = [
        DraftError("agent.unknown_field", "$", "the request has a field it may not have")
        for _ in sorted(set(doc) - set(fields))[:1]
    ] + [
        DraftError("agent.missing_field", f"$.{name}", "required")
        for name in fields
        if name not in doc
    ]
    if errors:
        raise DraftInvalidError(errors)
    return doc


def _name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= MAX_NAME_CHARS
        or value != value.strip()
        or any(unicodedata.category(c).startswith("C") for c in value)
    ):
        raise _bad(
            "agent.name", "$.name",
            f"1 to {MAX_NAME_CHARS} characters, no control or format characters, no space at "
            "either end",
        )  # fmt: skip
    return value


def _caller(value: object) -> str:
    if value not in CALLERS:
        raise _bad("agent.caller", "$.caller", "host-only or model")
    return str(value)


def _key(value: object) -> PublicKey:
    try:
        return parse_public_key(value)
    except PublicKeyError as exc:
        raise _bad("agent.key", "$.key", str(exc)) from None


class AgentService:
    def __init__(
        self,
        store: RegistrarStore,
        authority: ClientAuthority,
        tenants: TenantDirectory,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        require_issuer: bool = False,
        new_id: Callable[[], str] = new_agent_id,
        authority_timeout_s: float = AUTHORITY_TIMEOUT_S,
        lifecycle: object | None = None,
        directory_timeout_s: float = DIRECTORY_TIMEOUT_S,
    ) -> None:
        """``lifecycle``: where the tenant's versions are stored and published (M8-06). Without
        it, or where ``store`` doesn't share its lock, every agent's keys take a second person
        where publishes need two."""
        self._lifecycle = lifecycle
        self._directory_timeout_s = directory_timeout_s
        self._store = store
        self._authority = authority
        self._tenants = tenants
        self._clock = clock
        self._require_issuer = require_issuer
        self._new_id = new_id
        self._authority_timeout_s = authority_timeout_s

    # ------------------------------------------------------------------ helpers

    def _enter(
        self, decision: AuthzDecision, principal: Principal | None, route: tuple[str, str]
    ) -> tuple[TenantScope, ScopedRegistrarStore]:
        scope = _scope_of(decision, route)
        if principal is not None and self._require_issuer and principal.issuer is None:
            raise DecisionError("the principal has no issuer; the audit actor needs one")
        return scope, self._store.scoped_for_registrar(scope)

    async def _two_people(self, scope: TenantScope) -> bool:
        """Whether the tenant's publishes need two people. The tenant as it is now."""
        profile = await self._tenants.get(scope.tenant_id)
        if profile is None:
            raise TenantUnavailableError()
        return approval_required(profile)

    async def _needs_second_person(self, scope: TenantScope, caller_after: str) -> bool:
        """Whether letting something into an agent that is, or becomes, ``caller_after``
        waits for a second person, whatever else holds."""
        return caller_after == HOST_ONLY and await self._two_people(scope)

    def _reads_versions(self) -> bool:
        """Whether a registry write reads the tenant's versions under the publish's lock."""
        shares = getattr(self._store, "shares_publish_lock", None)
        return self._lifecycle is not None and shares is not None and shares(self._lifecycle)

    async def _two_people_now(self, scope: TenantScope) -> bool:
        """The tenant read afresh, inside a registry write. **A read that can't be made in
        time counts as two people.**"""
        invalidate = getattr(self._tenants, "invalidate", None)
        if invalidate is not None:
            invalidate(scope.tenant_id)
        try:
            async with asyncio.timeout(self._directory_timeout_s):
                return await self._two_people(scope)
        except TenantUnavailableError:
            raise
        except Exception as exc:
            logger.error("the tenant couldn't be read in a registry write (%s)", type(exc).__name__)
            return True

    async def _let_in_unless_two(
        self,
        scope: TenantScope,
        store: ScopedRegistrarStore,
        decision: AuthzDecision,
        principal: Principal,
        record: AgentRecord,
        changed: AgentRecord,
        action: str,
        thumbprints: tuple[str, ...],
        ask: Callable[[], Awaitable[Outcome]],
    ) -> Outcome:
        """A new key or an enable (M8-06). It asks for a second person where the tenant
        needs two and the agent is host-only, or may have a loosening. Both are settled again
        in the write's own step."""
        whoever = record.caller == HOST_ONLY or not self._reads_versions()
        if whoever and await self._two_people(scope):
            return await ask()
        waits = SecondPerson(partial(self._two_people_now, scope), whoever)
        try:
            return await self._let_in(
                store, decision, principal, record, changed, action, thumbprints,
                second_person=waits,
            )  # fmt: skip
        except SecondPersonNeededError:
            return await ask()

    @staticmethod
    def _no_room() -> AgentLimitError:
        return AgentLimitError(f"a tenant may register {MAX_AGENTS_PER_TENANT} agents in all")

    @staticmethod
    async def _get(store: ScopedRegistrarStore, agent_id: str) -> AgentRecord:
        record = await store.record(agent_id) if is_valid_agent_id(agent_id) else None
        if record is None:
            raise AgentUnknownError()
        return record

    def _event(
        self,
        record: AgentRecord,
        decision: AuthzDecision,
        principal: Principal,
        action: str,
        thumbprints: tuple[str, ...] = (),
        change_id: str | None = None,
    ) -> AgentEvent:
        r = record.registration
        return AgentEvent(
            self._clock(),
            r.tenant_id,
            r.agent_id,
            r.client_id,
            action,
            principal.actor,
            r.caller,
            r.enabled,
            thumbprints,
            change_id,
            decision.cross_tenant,
            principal.platform_operator,
        )

    async def _complete(
        self,
        store: ScopedRegistrarStore,
        decision: AuthzDecision,
        principal: Principal,
        agent_id: str,
    ) -> AgentRecord:
        """Tell the authorization server the agent's latest state, and mark it answered. If the
        agent changes meanwhile, tell it the newer one."""
        for _ in range(_ATTEMPTS):
            record = await self._get(store, agent_id)
            try:
                async with asyncio.timeout(self._authority_timeout_s):
                    await self._authority.apply(record.client_state())
            except Exception as exc:
                logger.warning(
                    "the authorization server did not take agent %s (%s)",
                    agent_id,
                    type(exc).__name__,
                )
                raise AuthorityUnavailableError(agent_id) from None
            try:
                return await store.confirm(
                    agent_id,
                    version=record.version,
                    actor=principal.actor,
                    at=self._clock(),
                    cross_tenant=decision.cross_tenant,
                    platform_operator=principal.platform_operator,
                )
            except StaleAgentError:
                continue
        raise AgentBusyError()

    async def _ask(
        self,
        store: ScopedRegistrarStore,
        decision: AuthzDecision,
        principal: Principal,
        *,
        kind: str,
        record: AgentRecord,
        caller: str,
        thumbprints: tuple[str, ...],
        new_key: PublicKey | None = None,
        name: str | None = None,
    ) -> Outcome:
        """Leave the change for a second person. Nothing else is written, anywhere."""
        if principal.service_account:  # a machine can't be one of the two people
            raise ServiceAccountRequestError()
        now = self._clock()
        change = AgentChange(
            id=new_change_id(),
            tenant_id=record.registration.tenant_id,
            kind=kind,
            agent_id=record.agent_id,
            caller=caller,
            thumbprints=tuple(sorted(thumbprints)),
            base_version=0 if kind == KIND_REGISTER else record.version,
            requested_by=principal.actor,
            requested_at=now,
            expires_at=now + CHANGE_TTL,
            name=name,
            new_key=new_key,
        )
        event = replace(
            self._event(
                record, decision, principal, EVENT_REQUESTED, change.thumbprints, change.id
            ),
            caller=caller,
        )
        try:
            await store.add_change(change, event, max_open=MAX_OPEN_CHANGES)
        except LimitReachedError:
            raise AgentLimitError(f"{MAX_OPEN_CHANGES} changes already wait for approval") from None
        return Outcome(change=change)

    async def _write(
        self,
        store: ScopedRegistrarStore,
        decision: AuthzDecision,
        principal: Principal,
        agent_id: str,
        make: Callable[[AgentRecord], tuple[AgentRecord, str, tuple[str, ...]] | None],
    ) -> AgentRecord:
        """Apply ``make`` to the agent as it is, again if it moves: for the changes that need
        nobody's approval and only take away. ``make`` returns the new record, the event and
        its keys, or None if there is nothing to change."""
        for _ in range(_ATTEMPTS):
            record = await self._get(store, agent_id)
            made = make(record)
            if made is None:
                return record
            changed, action, thumbprints = made
            changed = replace(changed, version=record.version + 1)
            try:
                await store.replace(
                    changed,
                    expected_version=record.version,
                    events=[self._event(changed, decision, principal, action, thumbprints)],
                )
                return changed
            except StaleAgentError:
                continue
        raise AgentBusyError()

    async def _let_in(
        self,
        store: ScopedRegistrarStore,
        decision: AuthzDecision,
        principal: Principal,
        record: AgentRecord,
        changed: AgentRecord,
        action: str,
        thumbprints: tuple[str, ...],
        *,
        second_person: SecondPerson | None = None,
    ) -> Outcome:
        """Write a change that lets something in and needs nobody else. It was decided on
        ``record``, so it is written on that version or not at all. With ``second_person``
        the store raises :class:`SecondPersonNeededError` if it waits after all."""
        changed = replace(changed, version=record.version + 1)
        try:
            await store.replace(
                changed,
                expected_version=record.version,
                events=[self._event(changed, decision, principal, action, thumbprints)],
                second_person=second_person,
            )
        except StaleAgentError:
            raise AgentBusyError() from None
        return Outcome(agent=await self._complete(store, decision, principal, record.agent_id))

    # ------------------------------------------------------------------ reading

    async def list_agents(self, decision: AuthzDecision) -> list[AgentRecord]:
        _, store = self._enter(decision, None, LIST)
        return list(await store.records())

    async def get(self, decision: AuthzDecision, agent_id: str) -> AgentRecord:
        _, store = self._enter(decision, None, READ)
        return await self._get(store, agent_id)

    async def list_changes(
        self,
        decision: AuthzDecision,
        *,
        status: str | None = None,
        cursor: str | None = None,
        limit: str | None = None,
    ) -> ChangePage:
        """One page of the tenant's requests, newest first, as the publish approvals are listed:
        50 unless asked, 100 at most. A pending one past its time reads, and is filtered, as
        expired. A bad status or limit raises :class:`InvalidApprovalQueryError`, a cursor this
        API didn't issue :class:`~guardrail_engine.admin.approvals.InvalidApprovalCursorError`."""
        _, store = self._enter(decision, None, LIST_CHANGES)
        if status is not None and status not in STATUSES:
            raise InvalidApprovalQueryError("status")
        n = parse_list_limit(limit)
        after = None if cursor is None else decode_approval_cursor(cursor, _CURSOR_ID)
        found = await store.changes(
            now=self._clock(),
            status=status,
            after=None if after is None else (after.requested_at, after.id),
            limit=n + 1,
        )
        page = tuple(found[:n])
        next_cursor = (
            encode_approval_cursor(ApprovalPosition(page[-1].requested_at, page[-1].id))
            if len(found) > n
            else None
        )
        return ChangePage(page, next_cursor)

    # ------------------------------------------------------------------ registering

    async def register(self, decision: AuthzDecision, principal: Principal, body: bytes) -> Outcome:
        scope, store = self._enter(decision, principal, REGISTER)
        doc = parse_body(body, ("name", "key", "caller"))
        name, key, caller = _name(doc["name"]), _key(doc["key"]), _caller(doc["caller"])
        # asked early, so that a request isn't left waiting for room that isn't there
        if await store.count_agents() >= MAX_AGENTS_PER_TENANT:
            raise self._no_room()
        agent_id = self._new_id()
        record = AgentRecord(
            AgentRegistration(
                scope.tenant_id, agent_id, CLIENT_ID_PREFIX + agent_id, caller, enabled=False
            ),
            (ListedKey(key),),
            enabling=True,
            name=name,
        )
        if await self._needs_second_person(scope, caller):
            return await self._ask(
                store, decision, principal, kind=KIND_REGISTER, record=record, caller=caller,
                thumbprints=(key.thumbprint,), new_key=key, name=name,
            )  # fmt: skip
        try:
            await store.create(
                record,
                [self._event(record, decision, principal, EVENT_REGISTERED, (key.thumbprint,))],
                max_agents=MAX_AGENTS_PER_TENANT,
            )
        except LimitReachedError:
            raise self._no_room() from None
        return Outcome(agent=await self._complete(store, decision, principal, agent_id))

    # ------------------------------------------------------------------ letting in

    async def enable(self, decision: AuthzDecision, principal: Principal, agent_id: str) -> Outcome:
        scope, store = self._enter(decision, principal, ENABLE)
        record = await self._get(store, agent_id)
        if record.registration.enabled or record.enabling:  # decided already: finish it
            return Outcome(agent=await self._complete(store, decision, principal, agent_id))
        ask = partial(
            self._ask, store, decision, principal, kind=KIND_ENABLE, record=record,
            caller=record.caller, thumbprints=record.thumbprints(),
        )  # fmt: skip
        return await self._let_in_unless_two(
            scope, store, decision, principal, record, replace(record, enabling=True),
            EVENT_ENABLE_ASKED, record.thumbprints(), ask,
        )  # fmt: skip

    async def set_caller(
        self, decision: AuthzDecision, principal: Principal, agent_id: str, body: bytes
    ) -> Outcome:
        scope, store = self._enter(decision, principal, SET_CALLER)
        caller = _caller(parse_body(body, ("caller",))["caller"])
        record = await self._get(store, agent_id)
        if record.caller == caller:
            return Outcome(agent=await self._complete(store, decision, principal, agent_id))
        if await self._needs_second_person(scope, caller):
            return await self._ask(
                store, decision, principal, kind=KIND_SET_CALLER, record=record, caller=caller,
                thumbprints=record.thumbprints(),
            )  # fmt: skip
        return await self._let_in(
            store, decision, principal, record, _with_caller(record, caller),
            EVENT_CALLER_CHANGED, record.thumbprints(),
        )  # fmt: skip

    async def add_key(
        self, decision: AuthzDecision, principal: Principal, agent_id: str, body: bytes
    ) -> Outcome:
        scope, store = self._enter(decision, principal, ADD_KEY)
        key = _key(parse_body(body, ("key",))["key"])
        record = await self._get(store, agent_id)
        listed = record.listed(key.thumbprint)
        if listed is not None and not listed.removing:  # decided already: finish it
            return Outcome(agent=await self._complete(store, decision, principal, agent_id))
        if listed is None and len(record.keys) >= MAX_KEYS:
            raise AgentLimitError(f"an agent may list {MAX_KEYS} keys: remove one first")
        changed = _with_key(record, key)
        ask = partial(
            self._ask, store, decision, principal, kind=KIND_ADD_KEY, record=record,
            caller=record.caller, thumbprints=changed.thumbprints(), new_key=key,
        )  # fmt: skip
        return await self._let_in_unless_two(
            scope, store, decision, principal, record, changed, EVENT_KEY_ADDED,
            (key.thumbprint,), ask,
        )  # fmt: skip

    # ------------------------------------------------------------------ cutting off

    async def disable(
        self, decision: AuthzDecision, principal: Principal, agent_id: str
    ) -> AgentRecord:
        """At once, whoever asks: the registry first, so the issuer signs nothing more."""
        _, store = self._enter(decision, principal, DISABLE)

        def off(record: AgentRecord) -> tuple[AgentRecord, str, tuple[str, ...]] | None:
            if not record.registration.enabled and not record.enabling:
                return None
            registration = replace(record.registration, enabled=False)
            return replace(record, registration=registration, enabling=False), EVENT_DISABLED, ()

        await self._write(store, decision, principal, agent_id, off)
        return await self._complete(store, decision, principal, agent_id)

    async def remove_key(
        self, decision: AuthzDecision, principal: Principal, agent_id: str, thumbprint: str
    ) -> AgentRecord:
        _, store = self._enter(decision, principal, REMOVE_KEY)

        def without(record: AgentRecord) -> tuple[AgentRecord, str, tuple[str, ...]] | None:
            listed = record.listed(thumbprint) if is_thumbprint(thumbprint) else None
            if listed is None:
                raise KeyUnknownError()
            if listed.removing:
                return None
            keys = tuple(replace(k, removing=True) if k is listed else k for k in record.keys)
            return replace(record, keys=keys), EVENT_KEY_REMOVED, (thumbprint,)

        await self._write(store, decision, principal, agent_id, without)
        return await self._complete(store, decision, principal, agent_id)

    async def sync(
        self, decision: AuthzDecision, principal: Principal, agent_id: str
    ) -> AgentRecord:
        """Finish what an unanswered authorization server left. It grants nothing that wasn't
        decided already."""
        _, store = self._enter(decision, principal, SYNC)
        return await self._complete(store, decision, principal, agent_id)

    # ------------------------------------------------------------------ the second person

    async def _open_change(
        self,
        store: ScopedRegistrarStore,
        decision: AuthzDecision,
        principal: Principal,
        change_id: str,
    ) -> tuple[AgentChange, AgentRecord | None]:
        change = await store.change(change_id)
        if change is None:
            raise ChangeUnknownError()
        if change.status != STATUS_PENDING:
            raise ChangeClosedError()
        record = await store.record(change.agent_id)
        if self._clock() >= change.expires_at:
            await self._close(store, decision, principal, change, record, EVENT_EXPIRED)
            raise ChangeExpiredError()
        return change, record

    async def _close(
        self,
        store: ScopedRegistrarStore,
        decision: AuthzDecision,
        principal: Principal,
        change: AgentChange,
        record: AgentRecord | None,
        action: str,
    ) -> bool:
        event = AgentEvent(
            self._clock(),
            change.tenant_id,
            change.agent_id,
            CLIENT_ID_PREFIX + change.agent_id if record is None else record.registration.client_id,
            action,
            principal.actor,
            change.caller,
            record is not None and record.registration.enabled,
            change.thumbprints,
            change.id,
            decision.cross_tenant,
            principal.platform_operator,
        )
        status = STATUS_EXPIRED if action == EVENT_EXPIRED else STATUS_CANCELLED
        return await store.close_change(change.id, status=status, event=event)

    async def cancel(self, decision: AuthzDecision, principal: Principal, change_id: str) -> None:
        _, store = self._enter(decision, principal, CANCEL)
        change, record = await self._open_change(store, decision, principal, change_id)
        if not await self._close(store, decision, principal, change, record, EVENT_CANCELLED):
            raise ChangeClosedError()

    async def approve(
        self, decision: AuthzDecision, principal: Principal, change_id: str, body: bytes
    ) -> AgentRecord:
        """The second person's yes, naming what they read: ``agent_id``, ``caller`` and
        ``keys``, every key's thumbprint."""
        _, store = self._enter(decision, principal, APPROVE)
        if principal.platform_operator:
            raise OperatorApprovalError()
        if principal.service_account:
            raise ServiceAccountApprovalError()
        doc = parse_body(body, ("agent_id", "caller", "keys"))
        change, record = await self._open_change(store, decision, principal, change_id)
        if principal.actor == change.requested_by:
            raise SelfApprovalError()
        keys = doc["keys"]
        if (
            doc["agent_id"] != change.agent_id
            or doc["caller"] != change.caller
            or not isinstance(keys, list)
            or not all(isinstance(k, str) for k in keys)
            or sorted(keys) != list(change.thumbprints)
        ):
            raise ApprovalMismatchError()
        made = _approved(change, record)
        if made is None:
            await self._close(store, decision, principal, change, record, EVENT_CANCELLED)
            raise ChangeStaleError()
        changed, action = made
        events = [
            self._event(
                changed, decision, principal, EVENT_APPROVED, change.thumbprints, change.id
            ),
            self._event(changed, decision, principal, action, change.thumbprints, change.id),
        ]
        try:
            await store.approve_change(
                change.id,
                approved_by=principal.actor,
                record=changed,
                expected_version=change.base_version,
                events=events,
                max_agents=MAX_AGENTS_PER_TENANT,
            )
        except LimitReachedError:  # others were registered since it was asked
            raise self._no_room() from None
        except ChangeNotPendingError:
            raise ChangeClosedError() from None
        except StaleAgentError:
            await self._close(store, decision, principal, change, record, EVENT_CANCELLED)
            raise ChangeStaleError() from None
        return await self._complete(store, decision, principal, change.agent_id)


def _with_caller(record: AgentRecord, caller: str) -> AgentRecord:
    return replace(record, registration=replace(record.registration, caller=caller))


def _with_key(record: AgentRecord, key: PublicKey) -> AgentRecord:
    """The record listing ``key`` as one to be at the authorization server."""
    others = tuple(k for k in record.keys if k.key.thumbprint != key.thumbprint)
    return replace(record, keys=(*others, ListedKey(key)))


def _approved(change: AgentChange, record: AgentRecord | None) -> tuple[AgentRecord, str] | None:
    """The record an approved change makes of ``record``, and its event; None if the change is
    stale. **It never lets in a key the approval doesn't name.**"""
    if change.kind == KIND_REGISTER:
        if record is not None or change.new_key is None or change.name is None:
            return None
        made = AgentRecord(
            AgentRegistration(
                change.tenant_id,
                change.agent_id,
                CLIENT_ID_PREFIX + change.agent_id,
                change.caller,
                enabled=False,
            ),
            (ListedKey(change.new_key),),
            enabling=True,
            name=change.name,
        )
        action = EVENT_REGISTERED
    elif record is None or record.version != change.base_version:
        return None
    else:
        if change.kind == KIND_ENABLE and record.caller == change.caller:
            made, action = replace(record, enabling=True), EVENT_ENABLE_ASKED
        elif change.kind == KIND_SET_CALLER:
            made, action = _with_caller(record, change.caller), EVENT_CALLER_CHANGED
        elif change.kind == KIND_ADD_KEY and change.new_key is not None:
            made, action = _with_key(record, change.new_key), EVENT_KEY_ADDED
        else:
            return None
        made = replace(made, version=record.version + 1)
    if made.caller != change.caller or not set(made.thumbprints()) <= set(change.thumbprints):
        return None
    return made, action


__all__ = [
    "ADD_KEY",
    "APPROVE",
    "CANCEL",
    "DISABLE",
    "ENABLE",
    "LIST",
    "LIST_CHANGES",
    "MAX_BODY_BYTES",
    "READ",
    "REGISTER",
    "REMOVE_KEY",
    "SET_CALLER",
    "SYNC",
    "AgentBusyError",
    "AgentLimitError",
    "AgentService",
    "AgentUnknownError",
    "ApprovalMismatchError",
    "AuthorityUnavailableError",
    "ChangeClosedError",
    "ChangeExpiredError",
    "ChangePage",
    "ChangeStaleError",
    "ChangeUnknownError",
    "KeyUnknownError",
    "Outcome",
    "parse_body",
]  # fmt: skip
