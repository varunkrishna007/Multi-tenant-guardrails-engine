"""What the M8-04 step 5 tests share: a fake authorization server that fails on command, keys,
people, and the registrar's service over either store."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from guardrail_engine.admin import agents as routes
from guardrail_engine.admin.agents import AgentService
from guardrail_engine.admin.lifecycle import InMemoryLifecycleStore
from guardrail_engine.authz.authorizer import Authorizer, InMemoryAuthzAudit
from guardrail_engine.authz.model import Principal, Role
from guardrail_engine.guard.tenants import InMemoryTenantDirectory, TenantProfile
from guardrail_engine.policy import TenantAttributes
from guardrail_engine.registrar.keys import parse_public_key
from guardrail_engine.registrar.memory import InMemoryRegistrarStore
from guardrail_engine.registrar.model import AuthorityError, ClientState
from guardrail_engine.store.memory import InMemoryPolicyStore

PLAIN, REGULATED, OPTED_IN, OTHER = "t_plainco", "t_regulated", "t_optedin", "t_otherco"
TENANTS = (PLAIN, REGULATED, OPTED_IN, OTHER)
ISSUER = "https://idp.test.invalid/"
ROUTE_NAMES = (
    "LIST",
    "READ",
    "REGISTER",
    "ENABLE",
    "DISABLE",
    "SYNC",
    "SET_CALLER",
    "ADD_KEY",
    "REMOVE_KEY",
    "LIST_CHANGES",
    "APPROVE",
    "CANCEL",
)
_ROUTE_OF = {"list_agents": "LIST", "get": "READ"}


def public_jwk(kind: str = "EC") -> dict:
    """A fresh public key, as an administrator would send it."""
    if kind == "EC":
        key = ec.generate_private_key(ec.SECP256R1()).public_key()
        return json.loads(ECAlgorithm.to_jwk(key))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
    made = json.loads(RSAAlgorithm.to_jwk(key))
    made.pop("key_ops", None)
    return made


def thumbprint(jwk: dict) -> str:
    return parse_public_key(jwk).thumbprint


def profiles() -> InMemoryTenantDirectory:
    def made(tenant, tier="standard", **kw):
        attributes = TenantAttributes(tenant_id=tenant, tier=tier)
        return TenantProfile.build(attributes, "insurance", slug=tenant.removeprefix("t_"), **kw)

    return InMemoryTenantDirectory(
        [
            made(PLAIN),
            made(REGULATED, "regulated"),
            made(OPTED_IN, require_two_person=True),
            made(OTHER, "regulated"),
        ]
    )


class FakeAuthority:
    """The authorization server's client management. ``next`` lists what the coming calls do:
    ``ok``, ``refuse`` (nothing changes), ``lost`` (it is done, and the answer doesn't arrive),
    ``late`` (no answer, and it is done only at :meth:`deliver`). It keeps to the port's rule:
    an older version never takes the place of a newer one."""

    def __init__(self) -> None:
        self.clients: dict[str, ClientState] = {}
        self.next: list[str] = []
        self.calls: list[ClientState] = []
        self._late: list[ClientState] = []
        self.watch = None
        """``async ()``: run after every change here, with the registry as it then is."""
        self.before = None
        """``async (state)``: run before a call is answered."""

    async def apply(self, state: ClientState) -> None:
        self.calls.append(state)
        if self.before is not None:
            await self.before(state)
        mode = self.next.pop(0) if self.next else "ok"
        if mode == "refuse":
            raise AuthorityError()
        if mode == "late":
            self._late.append(state)
            raise AuthorityError()
        await self._take(state)
        if mode == "lost":
            raise AuthorityError()

    async def _take(self, state: ClientState) -> None:
        held = self.clients.get(state.client_id)
        if held is not None and state.version < held.version:
            return  # an older write that arrived late
        if held is not None and state.version == held.version:
            assert state == held, "one version was two states"
        self.clients[state.client_id] = state
        if self.watch is not None:
            await self.watch()

    async def deliver(self) -> None:
        late, self._late = self._late, []
        for state in late:
            await self._take(state)

    def live_keys(self, client_id: str) -> set[str]:
        held = self.clients.get(client_id)
        return set() if held is None else {k.thumbprint for k in held.keys}


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def forward(self, **delta) -> None:
        self.now += timedelta(**delta)


def person(name: str, tenant: str, *roles: Role, operator=False, machine=False) -> Principal:
    return Principal(
        name,
        None if operator else tenant,
        frozenset(roles or (Role.GUARDRAIL_ADMIN,)),
        operator,
        ISSUER,
        service_account=machine,
    )


def lifecycle_beside(registry):
    """The lifecycle store a deployment has in the same database as ``registry``, with nothing
    published in it."""
    if isinstance(registry, InMemoryRegistrarStore):
        if registry.versions is None:
            registry.versions = InMemoryLifecycleStore(InMemoryPolicyStore(catalog=None))
        return registry.versions
    from guardrail_engine.store.adapters.postgres import PostgresLifecycleStore

    return PostgresLifecycleStore(
        registry._pool, catalog=None, operator_pool=registry._operator_pool
    )


class Registrar:
    """The service over ``store``, with people to call it as."""

    def __init__(self, store, **kwargs) -> None:
        if "lifecycle" not in kwargs:  # as the engine wires it: one database
            kwargs["lifecycle"] = lifecycle_beside(getattr(store, "real", store))
        self.store = store
        self.authority = FakeAuthority()
        self.clock = Clock()
        self.directory = profiles()
        self.audit = InMemoryAuthzAudit()
        self.authorizer = Authorizer(self.audit)
        self.service = AgentService(
            store, self.authority, self.directory, clock=self.clock, **kwargs
        )

    async def decision(self, who: Principal, route: tuple[str, str], tenant: str):
        decision = await self.authorizer.authorize(who, *route, tenant_id=tenant)
        assert decision.allowed, decision.reason
        return decision

    async def call(self, name: str, who: Principal, tenant: str, *args):
        route = getattr(routes, _ROUTE_OF.get(name, name.upper()))
        decision = await self.decision(who, route, tenant)
        method = getattr(self.service, name)
        if name in ("list_agents", "list_changes", "get"):
            return await method(decision, *args)
        return await method(decision, who, *args)

    async def register(self, who, tenant, *, caller="model", key=None, name="claims agent"):
        decision = await self.decision(who, routes.REGISTER, tenant)
        body = {"name": name, "caller": caller, "key": key or public_jwk()}
        return await self.service.register(decision, who, json.dumps(body).encode())

    async def add_key(self, who, tenant, agent_id, key):
        decision = await self.decision(who, routes.ADD_KEY, tenant)
        body = json.dumps({"key": key}).encode()
        return await self.service.add_key(decision, who, agent_id, body)

    async def set_caller(self, who, tenant, agent_id, caller):
        decision = await self.decision(who, routes.SET_CALLER, tenant)
        body = json.dumps({"caller": caller}).encode()
        return await self.service.set_caller(decision, who, agent_id, body)

    async def approve(self, who, tenant, change, **named):
        decision = await self.decision(who, routes.APPROVE, tenant)
        body = {
            "agent_id": change.agent_id,
            "caller": change.caller,
            "keys": list(change.thumbprints),
            **named,
        }
        return await self.service.approve(decision, who, change.id, json.dumps(body).encode())

    async def call_changes(self, who, tenant, **query):
        decision = await self.decision(who, routes.LIST_CHANGES, tenant)
        return await self.service.list_changes(decision, **query)

    async def record(self, tenant, agent_id):
        from guardrail_engine.tenant_scope import issue_scope

        return await self.store.scoped_for_registrar(issue_scope(tenant)).record(agent_id)

    async def events(self, tenant):
        from guardrail_engine.tenant_scope import issue_scope

        return await self.store.scoped_for_registrar(issue_scope(tenant)).agent_events()

    async def concurrently(self, *calls):
        return await asyncio.gather(*calls, return_exceptions=True)
