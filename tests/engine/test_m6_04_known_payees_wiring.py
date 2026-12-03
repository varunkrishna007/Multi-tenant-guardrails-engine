"""M6-04 step 4 in the engine: the tenant's list of known payees is built beside the run store,
the Admin API serves it, and a Guard Service of the same engine reads what it writes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
from engine_fixtures import TENANT, directory, profile, settings, verifier

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "guard"))

from test_engine_admin_app import Tokens
from test_m6_04_run_settings import MEMORY, SECRET

from guardrail_engine.admin import InMemoryDraftStore
from guardrail_engine.authz import InMemoryAuthzAudit, Principal, Role
from guardrail_engine.decision import FakeDecisionModel
from guardrail_engine.engine import build_engine
from guardrail_engine.engine.factory import RUN_PAYEE_KEY_ENV
from guardrail_engine.tenant_scope import issue_scope

IBAN = "GB29NWBK60161331926819"
ISSUER = "https://idp.test.invalid/"
URL = f"/v1/tenants/{TENANT}/guardrails/known-payees"
JSON = {"Content-Type": "application/json"}


def principals():
    def one(name, *roles):
        return Principal(name, TENANT, frozenset(roles), False, ISSUER)

    return {
        "admin": one("alice", Role.GUARDRAIL_ADMIN),
        "other": one("bob", Role.GUARDRAIL_ADMIN),
        "viewer": one("vic", Role.VIEWER),
    }


async def build(tier="standard"):
    return await build_engine(
        settings("test", **MEMORY), verifier=verifier(), tenants=directory(profile(tier=tier)),
        model=FakeDecisionModel(), authenticator=Tokens(**principals()),
        authz_audit=InMemoryAuthzAudit(), draft_store=InMemoryDraftStore(),
    )  # fmt: skip


def client(engine):
    transport = httpx.ASGITransport(app=engine.admin_app(), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://admin.test")


def bearer(who):
    return {"Authorization": f"Bearer {who}", **JSON}


async def test_the_list_is_built_with_the_key_the_admin_api_serves_it_and_the_guard_reads_it(
    monkeypatch,
):
    monkeypatch.setenv(RUN_PAYEE_KEY_ENV, SECRET)
    engine = await build()
    try:
        cache = engine.guard._known
        assert cache is not None and engine.known_payee_service is not None
        scope = issue_scope(TENANT)
        assert await cache.hashes(scope) == frozenset()
        async with client(engine) as c:
            made = await c.post(URL, content=json.dumps({"payee": IBAN}), headers=bearer("admin"))
            assert made.status_code == 201, made.text
            assert "payee" not in made.json() and "payee_hash" not in made.json()
            assert len(await cache.hashes(scope)) == 1, "told at once, in the same process"
            shown = await c.get(URL, headers=bearer("viewer"))
            assert [(e["status"], e["counts"]) for e in shown.json()["items"]] == [("active", True)]
            assert IBAN not in shown.text
            gone = await c.delete(f"{URL}/{made.json()['id']}", headers=bearer("admin"))
            assert gone.status_code == 200
            assert await cache.hashes(scope) == frozenset()
    finally:
        await engine.shutdown()


async def test_without_the_key_the_routes_refuse_and_the_guard_reads_nothing(monkeypatch):
    monkeypatch.delenv(RUN_PAYEE_KEY_ENV, raising=False)
    engine = await build()
    try:
        assert engine.guard._known is None
        async with client(engine) as c:
            refused = await c.post(
                URL, content=json.dumps({"payee": IBAN}), headers=bearer("admin")
            )
            assert (refused.status_code, refused.json()["error"]["code"]) == (
                503, "known_payees_unavailable"
            )  # fmt: skip
            assert (await c.get(URL, headers=bearer("viewer"))).json() == {"items": []}
    finally:
        await engine.shutdown()


async def test_a_viewer_cant_write_and_a_short_key_is_neither_taken_nor_repeated(
    monkeypatch, caplog
):
    monkeypatch.setenv(RUN_PAYEE_KEY_ENV, "short-key")
    engine = await build()
    try:
        assert engine.guard._known is None
        async with client(engine) as c:
            denied = await c.post(
                URL, content=json.dumps({"payee": IBAN}), headers=bearer("viewer")
            )
            assert denied.status_code == 403
    finally:
        await engine.shutdown()
    assert "short-key" not in caplog.text


async def test_over_http_a_two_person_tenants_entry_waits_for_another_admin(monkeypatch):
    monkeypatch.setenv(RUN_PAYEE_KEY_ENV, SECRET)
    engine = await build("regulated")
    try:
        cache = engine.guard._known
        async with client(engine) as c:
            made = await c.post(URL, content=json.dumps({"payee": IBAN}), headers=bearer("admin"))
            assert (made.status_code, made.json()["status"]) == (201, "pending")
            entry = made.json()["id"]
            assert await cache.hashes(issue_scope(TENANT)) == frozenset()
            body = json.dumps({"payee": IBAN})
            own = await c.post(f"{URL}/{entry}/approve", content=body, headers=bearer("admin"))
            assert (own.status_code, own.json()["error"]["code"]) == (403, "self_approval")
            bare = await c.post(f"{URL}/{entry}/approve", headers=bearer("other"))
            assert bare.status_code == 422, "the approver has to type the payee"
            wrong = json.dumps({"payee": "GB82WEST12345698766819"})  # the same last four
            refused = await c.post(f"{URL}/{entry}/approve", content=wrong, headers=bearer("other"))
            assert (refused.status_code, refused.json()["error"]["code"]) == (
                409, "known_payee_mismatch"
            )  # fmt: skip
            assert await cache.hashes(issue_scope(TENANT)) == frozenset()
            done = await c.post(f"{URL}/{entry}/approve", content=body, headers=bearer("other"))
            assert (done.status_code, done.json()["status"]) == (200, "active")
            assert len(await cache.hashes(issue_scope(TENANT))) == 1
            again = await c.post(f"{URL}/{entry}/approve", content=body, headers=bearer("other"))
            assert (again.status_code, again.json()["error"]["code"]) == (
                409, "known_payee_not_pending"
            )  # fmt: skip
            odd = await c.post(f"{URL}/not-an-entry/approve", content=body, headers=bearer("other"))
            assert (odd.status_code, odd.json()["error"]["code"]) == (404, "known_payee_not_found")
            gone = await c.delete(f"{URL}/kp_{'0' * 24}", headers=bearer("admin"))
            assert (gone.status_code, gone.json()["error"]["code"]) == (
                404,
                "known_payee_not_found",
            )
            name = await c.post(
                URL, content=json.dumps({"payee": "Acme Corp"}), headers=bearer("admin")
            )
            assert name.status_code == 422
            twice = await c.post(
                URL, content=json.dumps({"payee": IBAN.lower()}), headers=bearer("admin")
            )
            assert (twice.status_code, twice.json()["error"]["code"]) == (409, "already_listed")
    finally:
        await engine.shutdown()
