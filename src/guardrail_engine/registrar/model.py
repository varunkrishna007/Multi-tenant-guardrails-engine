"""What the registrar keeps and asks for (M8-04 step 5).

**The registry says what the authorization server should hold, and it says it first.** A change is
written to the registry, with its class A event, before the authorization server is told, and the
server is told the client's whole state each time, so telling it again finishes whatever failed.
Two rules follow, and a failure halfway can't break them:

* **The issuer takes an agent as enabled only once the authorization server has been told.** A
  change that lets an agent in marks it ``enabling``; ``enabled``, which is what the issuer reads,
  is set after the server has answered. A change that cuts an agent off clears ``enabled`` first.
* **Every key that may work at the authorization server is listed.** A key is listed before it is
  sent, and a removed one stays listed, as ``removing``, until the server has answered. So the
  keys an approver is shown are all the keys there may be.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Final, Protocol

from guardrail_engine.issuer.model import AgentRegistration
from guardrail_engine.registrar.keys import PublicKey
from guardrail_engine.tenant_scope import TenantScope

MAX_KEYS: Final = 4
"""Keys one agent may have listed: rotating needs two."""
MAX_AGENTS_PER_TENANT: Final = 500
MAX_OPEN_CHANGES: Final = 20
"""Changes of one tenant that may be waiting for a second person at once."""
CHANGE_TTL: Final = timedelta(hours=72)
"""As a publish approval's."""

KIND_REGISTER: Final = "register"
KIND_ENABLE: Final = "enable"
KIND_SET_CALLER: Final = "set_caller"
KIND_ADD_KEY: Final = "add_key"
KINDS: Final = (KIND_REGISTER, KIND_ENABLE, KIND_SET_CALLER, KIND_ADD_KEY)

STATUS_PENDING: Final = "pending"
STATUS_APPROVED: Final = "approved"
STATUS_CANCELLED: Final = "cancelled"
STATUS_EXPIRED: Final = "expired"
STATUSES: Final = (STATUS_PENDING, STATUS_APPROVED, STATUS_CANCELLED, STATUS_EXPIRED)

CHANGE_ID_PATTERN: Final = r"agc_[0-9a-f]{24}"


@dataclass(frozen=True, slots=True)
class ListedKey:
    key: PublicKey
    removing: bool = False
    """Taken off, but the authorization server hasn't answered: it may still work there."""


@dataclass(frozen=True, slots=True)
class AgentRecord:
    registration: AgentRegistration
    """The issuer's view. ``enabled`` here is the one it goes by."""
    keys: tuple[ListedKey, ...]
    enabling: bool = False
    """Let in, and not yet confirmed by the authorization server."""
    version: int = 1
    """Raised by every change anyone asks for. A change waiting for approval holds the one it
    was asked on."""
    applied_version: int = 0
    """The version the authorization server was last told, and answered."""
    name: str | None = None
    """Written by the tenant. None once offboarding has deleted it."""

    @property
    def agent_id(self) -> str:
        return self.registration.agent_id

    @property
    def caller(self) -> str:
        return self.registration.caller

    @property
    def unfinished(self) -> bool:
        """The authorization server hasn't confirmed the latest state."""
        return self.enabling or self.applied_version != self.version

    def listed(self, thumbprint: str) -> ListedKey | None:
        return next((k for k in self.keys if k.key.thumbprint == thumbprint), None)

    def thumbprints(self) -> tuple[str, ...]:
        """Every key that may work at the authorization server."""
        return tuple(sorted(k.key.thumbprint for k in self.keys))

    def client_state(self) -> ClientState:
        r = self.registration
        return ClientState(
            version=self.version,
            client_id=r.client_id,
            tenant_id=r.tenant_id,
            agent_id=r.agent_id,
            caller=r.caller,
            enabled=r.enabled or self.enabling,
            keys=tuple(k.key for k in self.keys if not k.removing),
        )

    def confirmed(self) -> AgentRecord:
        """The record once the authorization server has answered :meth:`client_state`."""
        return replace(
            self,
            registration=replace(
                self.registration, enabled=self.registration.enabled or self.enabling
            ),
            keys=tuple(k for k in self.keys if not k.removing),
            enabling=False,
            applied_version=self.version,
        )


@dataclass(frozen=True, slots=True)
class ClientState:
    """Everything the authorization server is to hold for one agent's client. The platform's
    fixed template is the rest: client credentials, ``private_key_jwt``, the one scope, and these
    three claims, which the client can't ask for."""

    version: int
    """The agent's version. **One version is always one state**, so a server that has taken a
    newer one has nothing to learn from an older one."""
    client_id: str
    tenant_id: str
    agent_id: str
    caller: str
    enabled: bool
    keys: tuple[PublicKey, ...]


class AuthorityError(Exception):
    """The authorization server didn't take the state. It may or may not have changed."""


class ClientAuthority(Protocol):
    """The authorization server's client management, as the registrar uses it."""

    async def apply(self, state: ClientState) -> None:
        """Make the client exactly ``state``, creating it if it isn't there: its keys (these and
        no others), its claims and whether it may get tokens. Raises :class:`AuthorityError`.

        **An adapter must keep to two rules.** The same state may be sent again, and that must
        succeed. **And an older ``version`` must never take the place of a newer one**, however
        late it arrives: a write that timed out can land after the next one, and would bring back
        a key that has since been removed, which nothing would then list. A server that can't
        compare versions needs its writes made in order behind something that can."""
        ...


@dataclass(frozen=True, slots=True)
class AgentChange:
    """A change waiting for a second person, and what that person approves: the agent, the caller
    setting it would have, and **every key** that may then work for it."""

    id: str
    tenant_id: str
    kind: str
    agent_id: str
    caller: str
    thumbprints: tuple[str, ...]
    base_version: int
    """The agent's version when this was asked (0 for a registration). Any change to the agent
    since then makes the request stale."""
    requested_by: str
    requested_at: datetime
    expires_at: datetime
    status: str = STATUS_PENDING
    approved_by: str | None = None
    name: str | None = None
    """A registration's."""
    new_key: PublicKey | None = None
    """A registration's key, or the one to add."""


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """A class A event: who did what to which agent. **No name, ever**: it is tenant-written
    text and these are kept."""

    at: datetime
    tenant_id: str
    agent_id: str
    client_id: str
    action: str
    actor: str
    caller: str
    enabled: bool
    thumbprints: tuple[str, ...] = ()
    """The key the action is about, or the keys a request or an approval names."""
    change_id: str | None = None
    cross_tenant: bool = False
    platform_operator: bool = False


EVENT_REGISTERED: Final = "registered"
EVENT_ENABLE_ASKED: Final = "enable_started"
EVENT_ENABLED: Final = "enabled"
EVENT_DISABLED: Final = "disabled"
EVENT_CALLER_CHANGED: Final = "caller_changed"
EVENT_KEY_ADDED: Final = "key_added"
EVENT_KEY_REMOVED: Final = "key_removed"
EVENT_REQUESTED: Final = "change_requested"
EVENT_APPROVED: Final = "change_approved"
EVENT_CANCELLED: Final = "change_cancelled"
EVENT_EXPIRED: Final = "change_expired"
EVENT_ACTIONS: Final = (
    EVENT_REGISTERED, EVENT_ENABLE_ASKED, EVENT_ENABLED, EVENT_DISABLED, EVENT_CALLER_CHANGED,
    EVENT_KEY_ADDED, EVENT_KEY_REMOVED, EVENT_REQUESTED, EVENT_APPROVED, EVENT_CANCELLED,
    EVENT_EXPIRED,
)  # fmt: skip


def shown_at(change: AgentChange, now: datetime) -> AgentChange:
    """``change`` with the status it has at ``now``: nothing has to close one that has waited
    too long for it to read as expired."""
    if change.status == STATUS_PENDING and now >= change.expires_at:
        return replace(change, status=STATUS_EXPIRED)
    return change


class StaleAgentError(Exception):
    """The agent changed since it was read."""


class ChangeNotPendingError(Exception):
    """The change waiting for approval isn't pending any more."""


class SecondPersonNeededError(Exception):
    """What would let something into the agent waits for a second person (M8-06). Nothing was
    written."""


@dataclass(frozen=True, slots=True)
class SecondPerson:
    """What a write that lets something in asks in its own step, once it holds the tenant's
    lock: does this wait for a second person after all? It does if ``two_people`` says the
    tenant's publishes need two, **and** the agent has a loosening in a stored version, or
    ``whoever`` is set."""

    two_people: Callable[[], Awaitable[bool]]
    """The tenant as it is when asked."""
    whoever: bool = False
    """The loosening isn't asked about: the agent is host-only, or the caller can't tell
    whether the versions can be read."""


class LimitReachedError(Exception):
    """The tenant has as many agents, or waiting requests, as the write allowed. Nothing was
    written."""


class ScopedRegistrarStore(Protocol):
    """One tenant's agents, as the registrar writes them. **Every write takes its events and
    makes them with it**, or neither.

    **A write of an agent and a publish of the tenant take one lock** (M8-06), so neither
    slips past the other: a publish reads the keys an approval names, and ``unless_loosened``
    reads the versions."""

    async def record(self, agent_id: str) -> AgentRecord | None: ...

    async def records(self) -> Sequence[AgentRecord]:
        """In agent id order."""
        ...

    async def count_agents(self) -> int:
        """Every registration, enabled or not: a row is never removed."""
        ...

    async def create(
        self, record: AgentRecord, events: Sequence[AgentEvent], *, max_agents: int
    ) -> None:
        """A new agent, which must not be enabled. **Counting and adding are one step**, so
        calls at once can't pass ``max_agents`` between them. Raises
        :class:`~guardrail_engine.issuer.model.AgentExistsError` or
        :class:`LimitReachedError`."""
        ...

    async def replace(
        self,
        record: AgentRecord,
        *,
        expected_version: int,
        events: Sequence[AgentEvent],
        second_person: SecondPerson | None = None,
    ) -> None:
        """Write the agent's caller, enabled, enabling, keys, version and applied version, if it
        still has ``expected_version``; else :class:`StaleAgentError`. With
        ``second_person``, :class:`SecondPersonNeededError` if it says the write waits
        (:class:`SecondPerson`). The agent has a loosening if **any stored version** of the
        tenant, in whatever mode it was published and whether or not it is active, assigns it a
        profile with ``loosens``. **That and the tenant are read in the write's own step, under
        the lock a publish takes.**"""
        ...

    async def confirm(self, agent_id: str, *, version: int, actor: str, at: datetime,
                      cross_tenant: bool, platform_operator: bool) -> AgentRecord:  # fmt: skip
        """The authorization server answered the state of ``version``: apply
        :meth:`AgentRecord.confirmed`, with an ``enabled`` event if that lets the agent in.
        Raises :class:`StaleAgentError` if the agent has moved on, and changes nothing."""
        ...

    async def change(self, change_id: str) -> AgentChange | None: ...

    async def changes(
        self,
        *,
        now: datetime,
        status: str | None = None,
        after: tuple[datetime, str] | None = None,
        limit: int,
    ) -> Sequence[AgentChange]:
        """Up to ``limit`` requests, newest first (by ``requested_at``, then id), strictly after
        the position ``after`` in that order. Each has **the status it has at** ``now``: a
        pending one past its time is ``expired``, and ``status`` filters on that."""
        ...

    async def add_change(self, change: AgentChange, event: AgentEvent, *, max_open: int) -> None:
        """A new pending request. **Counting and adding are one step:** raises
        :class:`LimitReachedError` if ``max_open`` requests already wait at its
        ``requested_at``."""
        ...

    async def close_change(self, change_id: str, *, status: str, event: AgentEvent) -> bool:
        """pending -> ``cancelled`` or ``expired``, with ``event``. False, and nothing written,
        if it isn't pending."""
        ...

    async def approve_change(
        self,
        change_id: str,
        *,
        approved_by: str,
        record: AgentRecord,
        expected_version: int,
        events: Sequence[AgentEvent],
        max_agents: int,
    ) -> None:
        """**One step: the approval and what it approves.** The change goes pending ->
        ``approved`` and ``record`` is written, as by :meth:`create` when ``expected_version``
        is 0 and by :meth:`replace` otherwise, with ``events``; or nothing happens. Raises
        :class:`ChangeNotPendingError` (one caller wins), :class:`StaleAgentError` or, for a
        new agent, :class:`LimitReachedError`."""
        ...

    async def agent_events(self) -> Sequence[AgentEvent]:
        """Oldest first."""
        ...


class RegistrarStore(Protocol):
    def scoped_for_registrar(self, scope: TenantScope) -> ScopedRegistrarStore: ...

    def shares_publish_lock(self, lifecycle: object) -> bool:
        """Whether a write here reads the versions ``lifecycle`` stores and takes the lock its
        publishes take (M8-06): the two are one database. **Where it can't be sure, False:**
        the keys of every agent then wait for a second person where publishes need two."""
        ...


__all__ = [
    "CHANGE_ID_PATTERN",
    "CHANGE_TTL",
    "EVENT_ACTIONS",
    "EVENT_APPROVED",
    "EVENT_CALLER_CHANGED",
    "EVENT_CANCELLED",
    "EVENT_DISABLED",
    "EVENT_ENABLED",
    "EVENT_ENABLE_ASKED",
    "EVENT_EXPIRED",
    "EVENT_KEY_ADDED",
    "EVENT_KEY_REMOVED",
    "EVENT_REGISTERED",
    "EVENT_REQUESTED",
    "KINDS",
    "KIND_ADD_KEY",
    "KIND_ENABLE",
    "KIND_REGISTER",
    "KIND_SET_CALLER",
    "MAX_AGENTS_PER_TENANT",
    "MAX_KEYS",
    "MAX_OPEN_CHANGES",
    "STATUSES",
    "STATUS_APPROVED",
    "STATUS_CANCELLED",
    "STATUS_EXPIRED",
    "STATUS_PENDING",
    "AgentChange",
    "AgentEvent",
    "AgentRecord",
    "AuthorityError",
    "ClientAuthority",
    "ClientState",
    "LimitReachedError",
    "ListedKey",
    "RegistrarStore",
    "ScopedRegistrarStore",
    "SecondPerson",
    "SecondPersonNeededError",
    "StaleAgentError",
]  # fmt: skip
