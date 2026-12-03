"""The tenant's list of known payees (M6-04 step 4, docs/m6-04-payee-named-design.md).

A list, per tenant, of **IBAN-shaped** payees that count as named by the user in every run of the
tenant. It is kept **outside the agent**: only a tenant administrator writes it, through the
Admin API, and a check can't add to it.

* **No payee in the clear and no hash leaves the service.** An entry keeps the keyed hash (the one
  a run keeps for a payee), the last four characters as a hint, and a label for people.
* **Where the tenant needs two people** (M5-02's ``approval_required``) **adding is a
  loosening:** the entry is ``pending`` until another human with ``guardrail_admin`` approves it,
  within 72 hours. Not the adder, not a platform operator, not a service account; and a service
  account can't add there, since a machine isn't one of the two. Removing takes one person
  always: it only tightens.
* **The second person types the payee again,** from their own records: the entry shows them only
  the last four characters, which an admin could match to an account of their own. The approval
  goes through only if the payee they typed hashes to the entry's; a mismatch is refused and
  written to the trail, with the hint only.
* Every add, approval, refused approval and removal is written to an append-only trail with the
  actor and the hint.
"""

from __future__ import annotations

import hmac
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol

from guardrail_engine.admin.approvals import (
    OperatorApprovalError,
    SelfApprovalError,
    ServiceAccountApprovalError,
    ServiceAccountRequestError,
    approval_required,
)
from guardrail_engine.admin.service import (
    DecisionError,
    DraftError,
    DraftInvalidError,
    DraftServiceError,
    TenantUnavailableError,
    _scope_of,
)
from guardrail_engine.authz.authorizer import AuthzDecision
from guardrail_engine.authz.model import Principal
from guardrail_engine.deterministic.money import is_iban_shaped, normalise_payee, payee_hash
from guardrail_engine.guard.known_payees import payee_key_check
from guardrail_engine.guard.run_ledger import MIN_PAYEE_KEY_BYTES
from guardrail_engine.guard.tenants import TenantDirectory
from guardrail_engine.policy.json_document import parse_json_text
from guardrail_engine.store.port import ScopeMismatchError
from guardrail_engine.tenant_scope import TenantScope

LIST = ("GET", "/v1/tenants/{tid}/guardrails/known-payees")
ADD = ("POST", "/v1/tenants/{tid}/guardrails/known-payees")
APPROVE = ("POST", "/v1/tenants/{tid}/guardrails/known-payees/{id}/approve")
REMOVE = ("DELETE", "/v1/tenants/{tid}/guardrails/known-payees/{id}")

MAX_ENTRIES: Final = 1_000
MAX_LABEL_CHARS: Final = 64
MAX_PAYEE_CHARS: Final = 128
MAX_BODY_BYTES: Final = 1_024
PENDING_TTL: Final = timedelta(hours=72)
ID_PATTERN: Final = re.compile(r"kp_[0-9a-f]{24}")
STATUSES: Final = ("pending", "active")
SWEEP_AFTER: Final = timedelta(days=7)
"""A pending entry that lapsed this long ago is no longer shown, and the next add deletes it."""


# --------------------------------------------------------------------------- errors


class KnownPayeeNotFoundError(DraftServiceError):
    """No such entry for this tenant (HTTP 404 ``known_payee_not_found``)."""


class KnownPayeeNotPendingError(DraftServiceError):
    """Only a pending entry can be approved (HTTP 409 ``known_payee_not_pending``)."""


class KnownPayeeExpiredError(DraftServiceError):
    """The entry waited more than 72 hours (HTTP 409 ``known_payee_expired``): add it again."""


class KnownPayeeMismatchError(DraftServiceError):
    """The payee the approver typed isn't the entry's (HTTP 409 ``known_payee_mismatch``). The
    refusal is in the trail, with the hint only."""


class AlreadyListedError(DraftServiceError):
    """The payee is on the list already, or waits there (HTTP 409 ``already_listed``)."""


class KnownPayeesFullError(DraftServiceError):
    """The tenant has as many entries as the list holds (HTTP 409 ``known_payees_full``)."""


class KnownPayeesUnavailableError(DraftServiceError):
    """This deployment has no payee key, so it can't hash a payee (HTTP 503
    ``known_payees_unavailable``)."""


# --------------------------------------------------------------------------- model


@dataclass(frozen=True, slots=True)
class KnownPayee:
    id: str
    tenant_id: str
    payee_hash: str = field(repr=False)
    key_check: str
    hint: str
    label: str
    status: str
    added_by: str
    added_at: datetime
    expires_at: datetime | None = None
    """When a pending entry lapses; None for an active one."""
    approved_by: str | None = None
    approved_at: datetime | None = None

    def expired(self, now: datetime) -> bool:
        return self.status == "pending" and self.expires_at is not None and now >= self.expires_at

    def shown_status(self, now: datetime) -> str:
        return "expired" if self.expired(now) else self.status


@dataclass(frozen=True, slots=True)
class KnownPayeeEvent:
    """A row of the class A trail: never the payee and never its hash."""

    at: datetime
    actor: str
    tenant_id: str
    action: str
    """``added``, ``approved``, ``refused`` (an approval whose payee didn't match) or
    ``removed``."""
    entry_id: str
    hint: str
    detail: str = ""
    cross_tenant: bool = False
    operator: bool = False


class KnownPayeeStore(Protocol):
    """A tenant-scoped store. ``tenant_id`` must be the scope's tenant (else
    :class:`ScopeMismatchError`). Every write is atomic with its event."""

    async def entries(self, tenant_id: str) -> list[KnownPayee]:
        """Every entry, oldest first."""
        ...

    async def get(self, tenant_id: str, entry_id: str) -> KnownPayee | None: ...

    async def add(
        self, tenant_id: str, entry: KnownPayee, event: KnownPayeeEvent, *, now: datetime
    ) -> None:
        """Raises :class:`AlreadyListedError` (the same hash under the same key is there) and
        :class:`KnownPayeesFullError` (active entries and those still pending at ``now`` come to
        :data:`MAX_ENTRIES`)."""
        ...

    async def approve(
        self,
        tenant_id: str,
        entry_id: str,
        *,
        approver: str,
        at: datetime,
        event: KnownPayeeEvent,
    ) -> KnownPayee:
        """Raises :class:`KnownPayeeNotFoundError`, :class:`KnownPayeeNotPendingError`,
        :class:`KnownPayeeExpiredError` and :class:`SelfApprovalError`."""
        ...

    async def remove(self, tenant_id: str, entry_id: str, event: KnownPayeeEvent) -> KnownPayee:
        """Raises :class:`KnownPayeeNotFoundError`."""
        ...

    async def record(self, tenant_id: str, event: KnownPayeeEvent) -> None:
        """Append an event of its own: a refused approval changes no entry."""
        ...

    async def events(self, tenant_id: str) -> list[KnownPayeeEvent]: ...

    async def hashes(self, scope: TenantScope, key_check: str) -> frozenset[str]:
        """The active entries' hashes written under ``key_check``: what the Guard Service reads
        (:class:`~guardrail_engine.guard.known_payees.KnownPayeeSource`)."""
        ...


class ScopedKnownPayeeStores(Protocol):
    def scoped(self, scope: TenantScope) -> KnownPayeeStore: ...


# --------------------------------------------------------------------------- in memory


@dataclass
class InMemoryKnownPayeeStore:
    """For tests and local runs."""

    _rows: dict[tuple[str, str], KnownPayee] = field(default_factory=dict)
    _events: list[KnownPayeeEvent] = field(default_factory=list)
    fail_events: bool = False
    """Test hook: every write fails, and writes nothing."""

    offboard_tables = ("tenant_known_payees",)

    def offboard_tenant(
        self, tenant_id: str, table: str, limit: int, *, count_only: bool = False
    ) -> dict[str, int]:
        """Delete (or count) a terminated tenant's entries (see ``TenantDataHolder``). The
        trail is class A and stays."""
        mine = [k for k in self._rows if k[0] == tenant_id]
        if not count_only:
            mine = mine[:limit]
            for k in mine:
                del self._rows[k]
        return {table: len(mine)}

    def scoped(self, scope: TenantScope) -> KnownPayeeStore:
        if not isinstance(scope, TenantScope):
            raise TypeError("scoped() takes a TenantScope")
        return _ScopedMemoryKnownPayees(self, scope)


class _ScopedMemoryKnownPayees:
    def __init__(self, store: InMemoryKnownPayeeStore, scope: TenantScope) -> None:
        self._store = store
        self._scope = scope

    def _check(self, tenant_id: str, event: KnownPayeeEvent | None = None) -> None:
        if tenant_id != self._scope.tenant_id or (
            event is not None and event.tenant_id != tenant_id
        ):
            raise ScopeMismatchError()
        if self._store.fail_events:
            raise ConnectionError("audit store down")

    def _mine(self, tenant_id: str) -> list[KnownPayee]:
        return [r for (t, _), r in self._store._rows.items() if t == tenant_id]

    async def entries(self, tenant_id: str) -> list[KnownPayee]:
        self._check(tenant_id)
        return sorted(self._mine(tenant_id), key=lambda r: (r.added_at, r.id))

    async def get(self, tenant_id: str, entry_id: str) -> KnownPayee | None:
        self._check(tenant_id)
        return self._store._rows.get((tenant_id, entry_id))

    async def add(
        self, tenant_id: str, entry: KnownPayee, event: KnownPayeeEvent, *, now: datetime
    ) -> None:
        self._check(tenant_id, event)
        for lapsed in [  # a pending entry that lapsed doesn't hold its payee, and is swept late
            r
            for r in self._mine(tenant_id)
            if r.expired(now)
            and (
                (r.payee_hash == entry.payee_hash and r.key_check == entry.key_check)
                or (r.expires_at is not None and now - r.expires_at >= SWEEP_AFTER)
            )
        ]:
            del self._store._rows[(tenant_id, lapsed.id)]
        mine = self._mine(tenant_id)
        if any(r.payee_hash == entry.payee_hash and r.key_check == entry.key_check for r in mine):
            raise AlreadyListedError()
        if sum(not r.expired(now) for r in mine) >= MAX_ENTRIES:
            raise KnownPayeesFullError()
        self._store._rows[(tenant_id, entry.id)] = entry
        self._store._events.append(event)

    async def approve(
        self,
        tenant_id: str,
        entry_id: str,
        *,
        approver: str,
        at: datetime,
        event: KnownPayeeEvent,
    ) -> KnownPayee:
        self._check(tenant_id, event)
        row = self._store._rows.get((tenant_id, entry_id))
        if row is None:
            raise KnownPayeeNotFoundError()
        if row.status != "pending":
            raise KnownPayeeNotPendingError()
        if row.expired(at):
            raise KnownPayeeExpiredError()
        if approver == row.added_by:
            raise SelfApprovalError()
        done = replace(row, status="active", expires_at=None, approved_by=approver, approved_at=at)
        self._store._rows[(tenant_id, entry_id)] = done
        self._store._events.append(event)
        return done

    async def remove(self, tenant_id: str, entry_id: str, event: KnownPayeeEvent) -> KnownPayee:
        self._check(tenant_id, event)
        row = self._store._rows.pop((tenant_id, entry_id), None)
        if row is None:
            raise KnownPayeeNotFoundError()
        self._store._events.append(event)
        return row

    async def record(self, tenant_id: str, event: KnownPayeeEvent) -> None:
        self._check(tenant_id, event)
        self._store._events.append(event)

    async def events(self, tenant_id: str) -> list[KnownPayeeEvent]:
        self._check(tenant_id)
        return [e for e in self._store._events if e.tenant_id == tenant_id]

    async def hashes(self, scope: TenantScope, key_check: str) -> frozenset[str]:
        if scope.tenant_id != self._scope.tenant_id:
            raise ScopeMismatchError()
        return frozenset(
            r.payee_hash
            for r in self._mine(scope.tenant_id)
            if r.status == "active" and r.key_check == key_check
        )


# --------------------------------------------------------------------------- the service


def _long_lapsed(entry: KnownPayee, now: datetime) -> bool:
    """A pending entry that lapsed :data:`SWEEP_AFTER` ago or more."""
    return (
        entry.expired(now)
        and entry.expires_at is not None
        and now - entry.expires_at >= SWEEP_AFTER
    )


def parse_add_request(body: bytes) -> tuple[str, str]:
    """``{"payee", "label"?}``: the payee and the label. Raises :class:`DraftInvalidError`."""
    doc, problems = parse_json_text(body)
    if problems:
        raise DraftInvalidError([DraftError(str(p.code), p.path, p.message) for p in problems])
    errors: list[DraftError] = []
    if not isinstance(doc, dict):
        raise DraftInvalidError(
            [DraftError("known_payees.request", "$", 'send {"payee": "...", "label"?: "..."}')]
        )
    for extra in sorted(set(doc) - {"payee", "label"}):
        errors.append(DraftError("known_payees.unknown_field", f"$.{extra}", "not a field"))
    payee = doc.get("payee")
    if not isinstance(payee, str) or not payee.strip():
        errors.append(DraftError("known_payees.payee", "$.payee", "the payee, as text"))
    elif len(payee) > MAX_PAYEE_CHARS:
        errors.append(
            DraftError("known_payees.payee", "$.payee", f"at most {MAX_PAYEE_CHARS} characters")
        )
    label = doc.get("label", "")
    if (
        not isinstance(label, str)
        or len(label) > MAX_LABEL_CHARS
        or (label and not label.isprintable())
    ):
        errors.append(
            DraftError(
                "known_payees.label", "$.label", f"printable text, at most {MAX_LABEL_CHARS}"
            )
        )
    if errors:
        raise DraftInvalidError(errors)
    return payee, label


def parse_approve_request(body: bytes) -> str:
    """``{"payee"}``: the payee the approver types from their own records."""
    doc, problems = parse_json_text(body)
    if problems:
        raise DraftInvalidError([DraftError(str(p.code), p.path, p.message) for p in problems])
    if not isinstance(doc, dict) or set(doc) != {"payee"}:
        raise DraftInvalidError(
            [
                DraftError(
                    "known_payees.request", "$",
                    'send {"payee": "..."}: the account, typed from your own records',
                )
            ]
        )  # fmt: skip
    payee = doc["payee"]
    if not isinstance(payee, str) or not payee.strip() or len(payee) > MAX_PAYEE_CHARS:
        raise DraftInvalidError([DraftError("known_payees.payee", "$.payee", "the payee, as text")])
    return payee


class KnownPayeeService:
    def __init__(
        self,
        stores: ScopedKnownPayeeStores,
        tenants: TenantDirectory,
        *,
        payee_key: bytes | None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        require_issuer: bool = False,
        on_change: Callable[[str], Any] | None = None,
    ) -> None:
        """``payee_key``: the deployment's (``GUARDRAIL_RUN_PAYEE_KEY``), or None, which leaves
        every write refused. ``on_change(tenant_id)``: told after each write, so a Guard Service in
        this process reads the list again at once."""
        if payee_key is not None and len(payee_key) < MIN_PAYEE_KEY_BYTES:
            raise ValueError(f"the payee key is at least {MIN_PAYEE_KEY_BYTES} bytes")
        self._stores = stores
        self._tenants = tenants
        self._key = None if payee_key is None else bytes(payee_key)
        self._clock = clock
        self._require_issuer = require_issuer
        self._on_change = on_change

    def __repr__(self) -> str:
        return "KnownPayeeService()"

    def _check_actor(self, principal: Principal) -> None:
        if self._require_issuer and principal.issuer is None:
            raise DecisionError("the principal has no issuer; the audit actor needs one")

    def _changed(self, tenant_id: str) -> None:
        if self._on_change is not None:
            self._on_change(tenant_id)

    @staticmethod
    def _event(
        entry: KnownPayee, decision: AuthzDecision, principal: Principal, action: str,
        at: datetime, detail: str = "",
    ) -> KnownPayeeEvent:  # fmt: skip
        return KnownPayeeEvent(
            at, principal.actor, entry.tenant_id, action, entry.id, entry.hint, detail,
            decision.cross_tenant, principal.platform_operator,
        )  # fmt: skip

    async def list_entries(self, decision: AuthzDecision) -> list[tuple[KnownPayee, str, bool]]:
        """Each entry with the status to show (``expired`` for a pending one that lapsed) and
        whether it **counts**: active, and written under the payee key this deployment holds. An
        entry of another key stays listed and counts for nothing. A pending entry that lapsed
        more than :data:`SWEEP_AFTER` ago isn't listed."""
        scope = _scope_of(decision, LIST)
        now = self._clock()
        current = None if self._key is None else payee_key_check(self._key)
        rows = await self._stores.scoped(scope).entries(scope.tenant_id)
        return [
            (r, r.shown_status(now), r.status == "active" and r.key_check == current)
            for r in rows
            if not _long_lapsed(r, now)
        ]

    async def add(
        self, decision: AuthzDecision, principal: Principal, body: bytes
    ) -> tuple[KnownPayee, str]:
        scope = _scope_of(decision, ADD)
        self._check_actor(principal)
        if self._key is None:
            raise KnownPayeesUnavailableError()
        payee, label = parse_add_request(body)
        written = normalise_payee(payee)
        if not is_iban_shaped(written):
            raise DraftInvalidError(
                [
                    DraftError(
                        "known_payees.payee_not_an_iban",
                        "$.payee",
                        "only a payee shaped like an IBAN can be named: a name has no written "
                        "form that two writings of it are known to share",
                    )
                ]
            )
        profile = await self._tenants.get(scope.tenant_id)
        if profile is None:
            raise TenantUnavailableError()
        two = approval_required(profile)
        if two and principal.service_account:  # a machine can't be one of the two people
            raise ServiceAccountRequestError()
        now = self._clock()
        entry = KnownPayee(
            id="kp_" + secrets.token_hex(12),
            tenant_id=scope.tenant_id,
            payee_hash=payee_hash(self._key, scope.tenant_id, written),
            key_check=payee_key_check(self._key),
            hint=written[-4:],
            label=label,
            status="pending" if two else "active",
            added_by=principal.actor,
            added_at=now,
            expires_at=now + PENDING_TTL if two else None,
        )
        event = self._event(
            entry, decision, principal, "added", now,
            "waits for a second person" if two else "active",
        )  # fmt: skip
        await self._stores.scoped(scope).add(scope.tenant_id, entry, event, now=now)
        self._changed(scope.tenant_id)
        return entry, entry.shown_status(now)

    async def approve(
        self, decision: AuthzDecision, principal: Principal, entry_id: str, body: bytes
    ) -> tuple[KnownPayee, str]:
        """Approve a pending entry **if the approver types the payee it holds**, from their own
        records. A payee that isn't the entry's is refused and written to the trail (the hint
        only)."""
        scope = _scope_of(decision, APPROVE)
        self._check_actor(principal)
        if principal.platform_operator:
            raise OperatorApprovalError()
        if principal.service_account:
            raise ServiceAccountApprovalError()
        if self._key is None:
            raise KnownPayeesUnavailableError()
        typed = parse_approve_request(body)
        store = self._stores.scoped(scope)
        row = await store.get(scope.tenant_id, entry_id)
        if row is None:
            raise KnownPayeeNotFoundError()
        now = self._clock()
        if row.status == "pending" and not row.expired(now) and principal.actor != row.added_by:
            written = normalise_payee(typed)
            if (
                not is_iban_shaped(written)
                or row.key_check != payee_key_check(self._key)
                or not hmac.compare_digest(
                    payee_hash(self._key, scope.tenant_id, written), row.payee_hash
                )
            ):
                refused = self._event(
                    row, decision, principal, "refused", now, "the payee typed isn't the entry's"
                )
                await store.record(scope.tenant_id, refused)
                raise KnownPayeeMismatchError()
        event = self._event(row, decision, principal, "approved", now)
        done = await store.approve(
            scope.tenant_id, entry_id, approver=principal.actor, at=now, event=event
        )
        self._changed(scope.tenant_id)
        return done, done.shown_status(now)

    async def remove(self, decision: AuthzDecision, principal: Principal, entry_id: str) -> None:
        scope = _scope_of(decision, REMOVE)
        self._check_actor(principal)
        store = self._stores.scoped(scope)
        row = await store.get(scope.tenant_id, entry_id)
        if row is None:
            raise KnownPayeeNotFoundError()
        now = self._clock()
        await store.remove(
            scope.tenant_id, entry_id, self._event(row, decision, principal, "removed", now)
        )
        self._changed(scope.tenant_id)


__all__ = [
    "ADD",
    "APPROVE",
    "ID_PATTERN",
    "LIST",
    "MAX_BODY_BYTES",
    "MAX_ENTRIES",
    "PENDING_TTL",
    "REMOVE",
    "SWEEP_AFTER",
    "AlreadyListedError",
    "InMemoryKnownPayeeStore",
    "KnownPayee",
    "KnownPayeeEvent",
    "KnownPayeeExpiredError",
    "KnownPayeeMismatchError",
    "KnownPayeeNotFoundError",
    "KnownPayeeNotPendingError",
    "KnownPayeeService",
    "KnownPayeeStore",
    "KnownPayeesFullError",
    "KnownPayeesUnavailableError",
    "ScopedKnownPayeeStores",
]
