"""M8-04 step 5 over HTTP: the agent routes behind the real authenticator and authorizer."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import jwt
import pytest
from test_admin_http import AUD, ISS, admin, auth, jwk, key, make_client  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "store"))

from registrar_env import (
    PLAIN,
    REGULATED,
    Clock,
    FakeAuthority,
    profiles,
    public_jwk,
    thumbprint,
)

from guardrail_engine.admin.adapters.fastapi_app import create_admin_app
from guardrail_engine.admin.agents import AgentService
from guardrail_engine.authz.authorizer import Authorizer, InMemoryAuthzAudit
from guardrail_engine.escalation import EscalationService, InMemoryEscalationStore
from guardrail_engine.registrar.memory import InMemoryRegistrarStore
from guardrail_engine.signing.adapters.oidc import (
    OidcConfig,
    PyJwtAuthenticator,
    StaticJwksSource,
)


class Web:
    def __init__(self, signing, made_admin) -> None:
        self.key, self.authority, self.clock = signing, FakeAuthority(), Clock()
        self.store = InMemoryRegistrarStore()
        self.ended: set[str] = set()
        self.service = AgentService(self.store, self.authority, profiles(), clock=self.clock)
        authenticator = PyJwtAuthenticator(
            OidcConfig(frozenset({ISS}), AUD), StaticJwksSource({"keys": [jwk(signing)]})
        )
        self.parts = {
            "authenticator": authenticator,
            "authorizer": Authorizer(InMemoryAuthzAudit(), tenant_ended=self.has_ended),
            "service": made_admin.service,
            "tools": made_admin.tools,
            "golden": made_admin.golden,
            "catalog": made_admin.catalog_service,
            "publisher": made_admin.publisher,
            "tool_registry": made_admin.tool_service,
            "floors": made_admin.floors,
            "repin": made_admin.repin,
            "calibration": made_admin.calibration,
            "rollout": made_admin.rollout,
            "escalations": EscalationService(InMemoryEscalationStore(), made_admin.golden),
            "decisions": made_admin.decisions,
            "stored_content": made_admin.stored_content_service,
            "nightly": made_admin.nightly_service,
            "approvals": made_admin.approvals,
            "metrics": made_admin.metrics,
        }
        self.client = None

    async def has_ended(self, tenant_id: str) -> bool:
        return tenant_id in self.ended

    async def send(
        self, method, tenant, path, body=None, *, who="amy", roles=None, token_tenant=None, **claims
    ):
        """To ``tenant``'s path, with a token for ``token_tenant`` (the same one unless said)."""
        headers = auth(
            self.key,
            *(roles or ["guardrail_admin"]),
            sub=who,
            tenant=token_tenant or tenant,
            **claims,
        )
        content = None
        if body is not None:
            content = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        response = await self.client.request(
            method,
            f"/v1/tenants/{tenant}/guardrails{path}",
            content=content,
            headers=headers,
        )
        return response


@pytest.fixture
async def web(key, admin):  # noqa: F811
    made = Web(key, admin)
    async with make_client(create_admin_app(**made.parts, agents=made.service)) as client:
        made.client = client
        yield made


def new_agent(caller="model", sent=None, name="claims agent"):
    return {"name": name, "caller": caller, "key": sent or public_jwk()}


async def test_an_agent_from_registration_to_removal(web):
    first, second = public_jwk(), public_jwk("RSA")
    made = await web.send("POST", PLAIN, "/agents", new_agent(sent=first))
    assert made.status_code == 201 and made.headers["cache-control"] == "no-store"
    agent = made.json()["agent"]
    agent_id = agent["agent_id"]
    assert agent == {
        "agent_id": agent_id,
        "client_id": "mute-" + agent_id,
        "name": "claims agent",
        "caller": "model",
        "enabled": True,
        "keys": [{"thumbprint": thumbprint(first), "algorithm": "ES256", "removing": False}],
        "unfinished": False,
    }
    added = await web.send("POST", PLAIN, f"/agents/{agent_id}/keys", {"key": second})
    assert added.status_code == 200 and len(added.json()["agent"]["keys"]) == 2
    caller = await web.send("PUT", PLAIN, f"/agents/{agent_id}/caller", {"caller": "host-only"})
    assert caller.json()["agent"]["caller"] == "host-only"
    removed = await web.send("DELETE", PLAIN, f"/agents/{agent_id}/keys/{thumbprint(first)}")
    assert [k["thumbprint"] for k in removed.json()["agent"]["keys"]] == [thumbprint(second)]
    off = await web.send("POST", PLAIN, f"/agents/{agent_id}/disable")
    assert off.json()["agent"]["enabled"] is False
    on = await web.send("POST", PLAIN, f"/agents/{agent_id}/enable")
    assert on.json()["agent"]["enabled"] is True
    assert (await web.send("POST", PLAIN, f"/agents/{agent_id}/sync")).status_code == 200
    one = await web.send("GET", PLAIN, f"/agents/{agent_id}", roles=["viewer"])
    listed = await web.send("GET", PLAIN, "/agents", roles=["viewer"])
    assert listed.json()["items"] == [one.json()["agent"]]


async def test_a_waiting_change_is_read_named_and_approved_by_another(web):
    sent = public_jwk()
    asked = await web.send("POST", REGULATED, "/agents", new_agent("host-only", sent))
    assert asked.status_code == 202
    change = asked.json()["change"]
    assert (change["kind"], change["caller"], change["keys"], change["new_key"]) == (
        "register",
        "host-only",
        [thumbprint(sent)],
        thumbprint(sent),
    )
    assert (change["status"], change["approved_by"]) == ("pending", None)
    [listed] = (await web.send("GET", REGULATED, "/agent-changes")).json()["items"]
    assert listed == change
    named = {k: change[k] for k in ("agent_id", "caller", "keys")}
    path = f"/agent-changes/{change['id']}/approve"

    own = await web.send("POST", REGULATED, path, named)
    assert (own.status_code, own.json()["error"]["code"]) == (403, "self_approval")
    ops = await web.send("POST", REGULATED, path, named, who="ops", operator=True)
    assert (ops.status_code, ops.json()["error"]["code"]) == (403, "operator_approval")
    other = await web.send("POST", REGULATED, path, {**named, "keys": []}, who="bo")
    assert (other.status_code, other.json()["error"]["code"]) == (409, "approval_mismatch")
    for body in ({**named, "extra": 1}, {"agent_id": named["agent_id"]}, b"not json"):
        bad = await web.send("POST", REGULATED, path, body, who="bo")
        assert bad.status_code == 422, bad.text
    done = await web.send("POST", REGULATED, path, named, who="bo")
    assert done.status_code == 200 and done.json()["agent"]["enabled"] is True
    again = await web.send("POST", REGULATED, path, named, who="bo")
    assert (again.status_code, again.json()["error"]["code"]) == (409, "change_not_pending")


async def test_a_service_account_cannot_approve(web, key):  # noqa: F811
    change = (await web.send("POST", REGULATED, "/agents", new_agent("host-only"))).json()["change"]
    claims = {
        "iss": ISS, "aud": AUD, "sub": "bot", "iat": int(time.time()),
        "exp": int(time.time()) + 300, "roles": ["guardrail_admin"], "tenant_id": REGULATED,
        "service_account": True,
    }  # fmt: skip
    machine = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})
    response = await web.client.post(
        f"/v1/tenants/{REGULATED}/guardrails/agent-changes/{change['id']}/approve",
        content=json.dumps({k: change[k] for k in ("agent_id", "caller", "keys")}),
        headers={"Authorization": f"Bearer {machine}", "Content-Type": "application/json"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "service_account_approval"


async def test_stale_expired_and_cancelled_changes_say_which(web):
    async def asked():
        made = await web.send("POST", REGULATED, "/agents", new_agent("host-only"))
        return made.json()["change"]

    def named(change):
        return {k: change[k] for k in ("agent_id", "caller", "keys")}

    change = await asked()
    cancelled = await web.send("POST", REGULATED, f"/agent-changes/{change['id']}/cancel")
    assert cancelled.json() == {"id": change["id"], "status": "cancelled"}
    late = await asked()
    web.clock.forward(hours=73)
    expired = await web.send(
        "POST", REGULATED, f"/agent-changes/{late['id']}/approve", named(late), who="bo"
    )
    assert (expired.status_code, expired.json()["error"]["code"]) == (409, "change_expired")
    base = await asked()
    agent = (
        await web.send(
            "POST", REGULATED, f"/agent-changes/{base['id']}/approve", named(base), who="bo"
        )
    ).json()["agent"]
    more = (
        await web.send(
            "POST", REGULATED, f"/agents/{agent['agent_id']}/keys", {"key": public_jwk()}
        )
    ).json()["change"]
    await web.send("POST", REGULATED, f"/agents/{agent['agent_id']}/disable")
    stale = await web.send(
        "POST", REGULATED, f"/agent-changes/{more['id']}/approve", named(more), who="bo"
    )
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "change_stale")


async def test_an_unanswering_server_is_502_naming_the_agent(web):
    web.authority.next = ["refuse"]
    failed = await web.send("POST", PLAIN, "/agents", new_agent())
    assert failed.status_code == 502
    error = failed.json()["error"]
    assert error["code"] == "authorization_server_unavailable"
    agent = (await web.send("GET", PLAIN, f"/agents/{error['agent_id']}")).json()["agent"]
    assert (agent["enabled"], agent["unfinished"]) == (False, True)
    done = await web.send("POST", PLAIN, f"/agents/{error['agent_id']}/sync")
    assert done.json()["agent"]["enabled"] is True


@pytest.mark.parametrize(
    ("method", "path", "code"),
    [
        ("GET", "/agents/ag_nobody", "agent_not_found"),
        ("GET", "/agents/not%20an%20id", "agent_not_found"),
        ("POST", "/agents/ag_nobody/disable", "agent_not_found"),
        ("POST", "/agent-changes/agc_000000000000000000000000/cancel", "change_not_found"),
        ("POST", "/agent-changes/nonsense/cancel", "change_not_found"),
        ("POST", "/agent-changes/nonsense/approve", "change_not_found"),
    ],
)
async def test_what_is_not_there_is_404(web, method, path, code):
    response = await web.send(method, PLAIN, path)
    assert (response.status_code, response.json()["error"]["code"]) == (404, code), response.text


async def test_an_unlisted_key_cannot_be_removed(web):
    agent = (await web.send("POST", PLAIN, "/agents", new_agent())).json()["agent"]
    for other in (thumbprint(public_jwk()), "short"):
        response = await web.send("DELETE", PLAIN, f"/agents/{agent['agent_id']}/keys/{other}")
        assert (response.status_code, response.json()["error"]["code"]) == (404, "key_not_found")


async def test_nobody_reaches_another_tenants_agents_or_writes_without_the_role(web):
    made = await web.send("POST", PLAIN, "/agents", new_agent())
    agent_id = made.json()["agent"]["agent_id"]
    calls = len(web.authority.calls)
    routes = [
        ("GET", "/agents"),
        ("POST", "/agents"),
        ("GET", f"/agents/{agent_id}"),
        ("POST", f"/agents/{agent_id}/enable"),
        ("POST", f"/agents/{agent_id}/disable"),
        ("POST", f"/agents/{agent_id}/sync"),
        ("PUT", f"/agents/{agent_id}/caller"),
        ("POST", f"/agents/{agent_id}/keys"),
        ("DELETE", f"/agents/{agent_id}/keys/{'a' * 43}"),
        ("GET", "/agent-changes"),
        ("POST", "/agent-changes/agc_000000000000000000000000/approve"),
        ("POST", "/agent-changes/agc_000000000000000000000000/cancel"),
    ]
    for method, path in routes:
        outsider = await web.send(method, PLAIN, path, token_tenant=REGULATED)
        assert outsider.status_code == 403, (method, path)
        assert outsider.json()["error"]["message"] == "tenant_mismatch"
        viewer = await web.send(method, PLAIN, path, roles=["viewer"])
        if method == "GET":
            assert viewer.status_code == 200
        else:
            assert viewer.status_code == 403 and viewer.json()["error"]["message"] == "missing_role"
        none = await web.client.request(method, f"/v1/tenants/{PLAIN}/guardrails{path}")
        assert none.status_code == 401, (method, path)
    assert len(web.authority.calls) == calls


async def test_a_private_key_a_claim_or_a_big_body_is_refused(web):
    private = {**public_jwk(), "d": "c2VjcmV0LXByaXZhdGUtcGFydA"}
    response = await web.send("POST", PLAIN, "/agents", new_agent(sent=private))
    assert response.status_code == 422 and "c2VjcmV0" not in response.text
    chosen = {**new_agent(), "agent_id": "ag_mine", "tenant_id": REGULATED}
    assert (await web.send("POST", PLAIN, "/agents", chosen)).status_code == 422
    big = json.dumps(new_agent()).encode() + b" " * 9_000
    assert (await web.send("POST", PLAIN, "/agents", big)).status_code == 413
    assert (await web.send("GET", PLAIN, "/agents")).json()["items"] == []
    assert web.authority.calls == []


async def test_the_requests_are_listed_with_a_limit_a_cursor_and_a_status(web):
    made = []
    for _ in range(3):
        web.clock.forward(seconds=1)
        asked = await web.send("POST", REGULATED, "/agents", new_agent("host-only"))
        made.append(asked.json()["change"]["id"])
    await web.send("POST", REGULATED, f"/agent-changes/{made[0]}/cancel")

    async def listed(query):
        response = await web.send("GET", REGULATED, f"/agent-changes{query}", roles=["viewer"])
        assert response.status_code == 200, response.text
        return response.json()

    first = await listed("?limit=2")
    assert [c["id"] for c in first["items"]] == [made[2], made[1]]
    rest = await listed(f"?limit=2&cursor={first['next_cursor']}")
    assert [c["id"] for c in rest["items"]] == [made[0]] and rest["next_cursor"] is None
    assert [c["id"] for c in (await listed("?status=cancelled"))["items"]] == [made[0]]
    assert len((await listed("?status=pending"))["items"]) == 2
    assert (await listed(""))["next_cursor"] is None
    for query, code in (
        ("?limit=0", "invalid_query"),
        ("?limit=1000", "invalid_query"),
        ("?status=open", "invalid_query"),
        ("?cursor=nonsense", "invalid_cursor"),
    ):
        bad = await web.send("GET", REGULATED, f"/agent-changes{query}")
        assert (bad.status_code, bad.json()["error"]["code"]) == (400, code), query


@pytest.mark.parametrize("operator", [False, True], ids=["its administrator", "an operator"])
async def test_a_terminated_tenants_agent_routes_are_refused_for_everyone(web, operator):
    agent = (await web.send("POST", PLAIN, "/agents", new_agent())).json()["agent"]
    waiting = await web.send("POST", REGULATED, "/agents", new_agent("host-only"))
    change = waiting.json()["change"]
    web.ended |= {PLAIN, REGULATED}
    calls = len(web.authority.calls)
    for tenant, method, path in (
        (PLAIN, "GET", "/agents"),
        (PLAIN, "POST", "/agents"),
        (PLAIN, "POST", f"/agents/{agent['agent_id']}/disable"),
        (PLAIN, "POST", f"/agents/{agent['agent_id']}/sync"),
        (REGULATED, "GET", "/agent-changes"),
        (REGULATED, "POST", f"/agent-changes/{change['id']}/approve"),
    ):
        who = {"who": "ops", "operator": True} if operator else {"who": "bo"}
        refused = await web.send(method, tenant, path, **who)
        assert refused.status_code == 403, (method, path, refused.text)
        assert refused.json()["error"]["code"] == "tenant_terminated", (method, path)
    assert len(web.authority.calls) == calls


async def test_an_app_given_no_registrar_has_no_agent_routes(key, admin):  # noqa: F811
    made = Web(key, admin)
    async with make_client(create_admin_app(**made.parts)) as client:
        made.client = client
        for path in ("/agents", "/agent-changes"):
            assert (await made.send("GET", PLAIN, path)).status_code == 404
