"""M8-04 step 6: starting a run, and the exchange of a token with a run's handle. Offline."""

from __future__ import annotations

import logging
import time
from urllib.parse import urlencode

import httpx
import pytest
from agent_auth_fixtures import (
    AGENT,
    AS_ISSUER,
    OTHER_AGENT,
    OTHER_CLIENT,
    OTHER_TENANT,
    RESOURCE,
    TENANT,
    Jwks,
    claims,
)
from test_m8_04_issuer import AS_KEYS, Kit, form, post

from guardrail_engine.client_window import ClientWindow
from guardrail_engine.issuer import wire
from guardrail_engine.issuer.adapters.run_app import create_run_start_app
from guardrail_engine.issuer.memory import InMemoryRunStore
from guardrail_engine.issuer.model import TooManyRunsError
from guardrail_engine.issuer.runs import (
    DEFAULT_RUN_LIFETIME_S,
    DEFAULT_STARTS_PER_MINUTE,
    RunStarter,
    RunStartRefused,
    TooManyStartsError,
)
from guardrail_engine.issuer.service import (
    ContextIssuer,
    ExchangeRefused,
    IssuerUnavailableError,
    handle_hash,
)
from guardrail_engine.signing.adapters.agent_token import JwtAgentTokenVerifier

RUN_URI = "https://issuer-runs.test.invalid/runs"
SECOND_AGENT, SECOND_CLIENT = "ag_second00001", "agent-second"


class Ahead:
    """The real clock, put forward by ``by`` seconds."""

    def __init__(self) -> None:
        self.by = 0.0

    def __call__(self) -> float:
        return time.time() + self.by


class RunKit(Kit):
    """The exchange kit with a run store, and a starter for the run-start audience."""

    def __init__(self) -> None:
        super().__init__()
        self.runs = InMemoryRunStore(self.registry)
        self.clock = Ahead()
        self.run_keys = Jwks(AS_KEYS)
        self.issuer = ContextIssuer(
            self.issuer._verifier,
            self.registry,
            self.is_active,
            self.signer,
            clock=self.clock,
            runs=self.runs,
        )
        self.starter = self.make_starter()

    def make_starter(self, **options) -> RunStarter:
        values = {"mcp_resource": RESOURCE, "clock": self.clock, **options}
        return RunStarter(
            JwtAgentTokenVerifier(AS_ISSUER, RUN_URI, self.run_keys),
            self.registry,
            self.is_active,
            self.runs,
            **values,
        )


@pytest.fixture
async def kit():
    k = RunKit()
    await k.register(caller="host-only")
    return k


def token(**changes) -> str:
    """The token the agent sends to the MCP server."""
    return AS_KEYS.sign(claims(**{"mute_caller": "host-only", **changes}))


def run_token(**changes) -> str:
    """The token for the run-start entry."""
    return token(aud=RUN_URI, **changes)


def of(agent_id, client_id, **changes):
    return {"mute_agent": agent_id, "client_id": client_id, "sub": client_id, **changes}


async def not_started(kit, subject, starter=None) -> str:
    with pytest.raises(RunStartRefused) as why:
        await (starter or kit.starter).start(subject)
    return why.value.reason


async def not_exchanged(kit, subject, handle) -> str:
    with pytest.raises(ExchangeRefused) as why:
        await kit.issuer.exchange(subject, handle)
    return why.value.reason


async def run_in(kit, subject, handle):
    issued = await kit.issuer.exchange(subject, handle)
    verified = kit.contexts.verify(issued.context)
    return verified.run_id, verified.run_started_at


# --------------------------------------------------------------------------- starting


async def test_a_run_is_an_opaque_handle_and_only_its_hash_is_kept(kit):
    before = int(time.time())
    started = await kit.starter.start(run_token())
    assert wire.is_run_handle(started.handle) and started.expires_in == DEFAULT_RUN_LIFETIME_S
    assert started.handle not in repr(started)
    [((tenant, kept), run)] = kit.runs._runs.items()
    assert (tenant, kept) == (TENANT, handle_hash(started.handle))
    assert (run.tenant_id, run.agent_id) == (TENANT, AGENT)
    assert before <= run.started_at <= int(time.time())
    assert run.expires_at - run.started_at == DEFAULT_RUN_LIFETIME_S
    assert started.handle not in repr(kit.runs._runs) and run.run_id not in started.handle
    second = await kit.starter.start(run_token())
    assert second.handle != started.handle and len({r.run_id for r in kit.runs._runs.values()}) == 2


async def test_a_context_with_the_handle_names_the_run_the_same_each_time(kit):
    handle = (await kit.starter.start(run_token())).handle
    [run] = kit.runs._runs.values()
    assert await run_in(kit, token(), handle) == (run.run_id, run.started_at)
    kit.clock.by = 200  # later, within the token's life
    assert await run_in(kit, token(), handle) == (run.run_id, run.started_at)
    kit.clock.by = 0
    plain = kit.contexts.verify((await kit.issuer.exchange(token())).context)
    assert (plain.run_id, plain.run_started_at, plain.agent_id) == (None, None, AGENT)


@pytest.mark.parametrize(
    "audience",
    [
        RESOURCE,
        [RESOURCE],
        [RUN_URI, RESOURCE],
        [RESOURCE, RUN_URI],
        [RUN_URI, "https://elsewhere.test.invalid"],
        "https://elsewhere.test.invalid",
    ],
    ids=["the MCP server", "it, in a list", "both", "both, turned", "and another", "another"],
)
async def test_a_token_whose_only_audience_is_not_run_start_starts_nothing(kit, audience):
    assert await not_started(kit, token(aud=audience)) == "wrong_audience"
    assert kit.runs._runs == {}


async def test_a_run_start_token_gets_no_context(kit):
    """So the host's two tokens can't be used one for the other."""
    assert await not_exchanged(kit, run_token(), None) == "wrong_audience"


@pytest.mark.parametrize("resource", [RESOURCE, RESOURCE + "/"])
def test_a_starter_set_to_the_mcp_servers_audience_does_not_start(resource):
    k = RunKit()
    with pytest.raises(ValueError, match="could start runs"):
        RunStarter(
            JwtAgentTokenVerifier(AS_ISSUER, resource, k.run_keys),
            k.registry,
            k.is_active,
            k.runs,
            mcp_resource=RESOURCE,
        )


@pytest.mark.parametrize(
    "options",
    [
        {"mcp_resource": ""},
        {"lifetime_s": 59},
        {"lifetime_s": 7 * 86_400 + 1},
        {"max_per_agent": 0},
        {"starts_per_minute": 0},
        {"max_per_agent": 3, "max_per_tenant": 2},
    ],
    ids=str,
)
def test_a_starters_settings_are_checked(options):
    with pytest.raises(ValueError):
        RunKit().make_starter(**options)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"client_id": "agent-unknown", "sub": "agent-unknown"}, "not_registered"),
        ({"mute_tenant": OTHER_TENANT}, "not_registered"),
        ({"mute_agent": OTHER_AGENT}, "agent_mismatch"),
        ({"mute_caller": "model"}, "caller_mismatch"),
        ({"scope": "openid"}, "insufficient_scope"),
        ({"iss": "https://elsewhere.test.invalid"}, "wrong_issuer"),
        ({"iat": 1, "exp": 301}, "expired"),
    ],
)
async def test_the_registry_checks_are_the_exchanges(kit, changes, expected):
    assert await not_started(kit, run_token(**changes)) == expected
    assert kit.runs._runs == {}


async def test_a_token_in_the_verifiers_leeway_starts_nothing(kit):
    now = int(time.time())
    assert await not_started(kit, run_token(iat=now - 300, exp=now - 5)) == "expiring"


async def test_a_model_agent_starts_no_run(kit):
    await kit.register(agent_id=OTHER_AGENT, client_id=OTHER_CLIENT, caller="model")
    theirs = run_token(**of(OTHER_AGENT, OTHER_CLIENT, mute_caller="model"))
    assert await not_started(kit, theirs) == "run_not_host_only"


async def test_a_disabled_agent_or_an_inactive_tenant_starts_nothing(kit):
    await kit.set_enabled(AGENT, False)
    assert await not_started(kit, run_token()) == "disabled"
    await kit.set_enabled(AGENT, True)
    kit.active.remove(TENANT)
    assert await not_started(kit, run_token()) == "tenant_not_active"


@pytest.mark.parametrize("what", ["the keys", "the directory", "the run store"])
async def test_when_run_start_cannot_decide_it_says_so_and_starts_nothing(kit, what):
    if what == "the keys":
        kit.run_keys.down = True
    elif what == "the directory":
        kit.directory_down = True
    else:

        class Down:
            def scoped(self, scope):
                raise ConnectionError("the run store is down")

        kit.starter._runs = Down()
    with pytest.raises(IssuerUnavailableError):
        await kit.starter.start(run_token())
    assert kit.runs._runs == {}


# --------------------------------------------------------------------------- using a handle


async def test_a_handle_picks_only_among_the_tokens_own_agents_runs(kit):
    await kit.register(agent_id=SECOND_AGENT, client_id=SECOND_CLIENT, caller="host-only")
    await kit.register(
        tenant_id=OTHER_TENANT, agent_id=OTHER_AGENT, client_id=OTHER_CLIENT, caller="host-only"
    )
    mine = (await kit.starter.start(run_token())).handle
    colleague = of(SECOND_AGENT, SECOND_CLIENT)
    stranger = of(OTHER_AGENT, OTHER_CLIENT, mute_tenant=OTHER_TENANT)
    assert await not_exchanged(kit, token(**colleague), mine) == "run_other_agent"
    assert await not_exchanged(kit, token(**stranger), mine) == "run_unknown"
    assert (await run_in(kit, token(), mine))[0].startswith("run_")


@pytest.mark.parametrize(
    "handle",
    [
        wire.RUN_HANDLE_PREFIX + "A" * 43,
        wire.RUN_HANDLE_PREFIX + "A" * 42,
        wire.RUN_HANDLE_PREFIX + "A" * 44,
        "run_1",
        "",
        "é" * 47,
        wire.RUN_HANDLE_PREFIX + "A" * 42 + "\n",
    ],
)
async def test_a_handle_the_issuer_did_not_give_gets_no_context(kit, handle):
    await kit.starter.start(run_token())
    assert await not_exchanged(kit, token(), handle) == "run_unknown"


async def test_the_runs_own_id_is_no_handle(kit):
    await kit.starter.start(run_token())
    [run] = kit.runs._runs.values()
    assert await not_exchanged(kit, token(), run.run_id) == "run_unknown"


async def test_an_agent_made_a_model_one_cannot_use_its_runs(kit):
    handle = (await kit.starter.start(run_token())).handle
    registration = await kit.agents().get(AGENT)
    from dataclasses import replace

    kit.registry._agents[(TENANT, AGENT)] = replace(registration, caller="model")
    assert await not_exchanged(kit, token(mute_caller="model"), handle) == "run_not_host_only"
    assert (await kit.issuer.exchange(token(mute_caller="model"))).context  # in no run


async def test_disabling_an_agent_ends_its_runs_for_good(kit):
    handle = (await kit.starter.start(run_token())).handle
    run = await run_in(kit, token(), handle)
    await kit.set_enabled(AGENT, False)
    assert await not_exchanged(kit, token(), handle) == "disabled"
    assert kit.runs._runs == {}
    await kit.set_enabled(AGENT, True)
    assert await not_exchanged(kit, token(), handle) == "run_unknown"  # gone, not resting
    fresh = (await kit.starter.start(run_token())).handle
    assert (await run_in(kit, token(), fresh))[0] != run[0]
    assert (await kit.issuer.exchange(token())).context  # a call in no run needs none


async def test_ending_one_agents_runs_leaves_the_others_theirs(kit):
    await kit.register(agent_id=SECOND_AGENT, client_id=SECOND_CLIENT, caller="host-only")
    colleague = of(SECOND_AGENT, SECOND_CLIENT)
    await kit.starter.start(run_token())
    theirs = (await kit.starter.start(run_token(**colleague))).handle
    await kit.set_enabled(AGENT, False)
    assert [r.agent_id for r in kit.runs._runs.values()] == [SECOND_AGENT]
    assert await run_in(kit, token(**colleague), theirs)


async def test_disabling_and_enabling_is_the_way_out_of_a_full_cap(kit):
    starter = kit.make_starter(max_per_agent=2, max_per_tenant=2)
    for _ in range(2):
        await starter.start(run_token())
    with pytest.raises(TooManyRunsError):
        await starter.start(run_token())
    await kit.set_enabled(AGENT, False)
    await kit.set_enabled(AGENT, True)
    assert (await starter.start(run_token())).handle


async def test_an_agent_cut_off_while_its_start_is_under_way_keeps_no_run(kit):
    """The registry is read first and the run kept after: a disable between the two has ended
    the agent's runs already, so the run must not be added."""
    real = kit.runs.scoped

    class DisabledJustBefore:
        def scoped(self, scope):
            inner = real(scope)

            class Scoped:
                async def add(self, *args, **kwargs):
                    await kit.set_enabled(AGENT, False)
                    return await inner.add(*args, **kwargs)

            return Scoped()

    kit.starter._runs = DisabledJustBefore()
    assert await not_started(kit, run_token()) == "disabled"
    assert kit.runs._runs == {}


# --------------------------------------------------------------------------- how often


async def test_an_agent_starts_so_many_runs_a_minute_on_a_copy_and_no_more(kit):
    await kit.register(agent_id=SECOND_AGENT, client_id=SECOND_CLIENT, caller="host-only")
    clock = Ahead()
    starter = kit.make_starter(rate_clock=lambda: clock.by)
    one = run_token()  # one token, used again and again
    for _ in range(DEFAULT_STARTS_PER_MINUTE):
        await starter.start(one)
    for _ in range(3):
        with pytest.raises(TooManyStartsError):
            await starter.start(one)
    assert len(kit.runs._runs) == DEFAULT_STARTS_PER_MINUTE == 60
    assert await starter.start(run_token(**of(SECOND_AGENT, SECOND_CLIENT)))  # its own count
    clock.by = 59.9
    with pytest.raises(TooManyStartsError):
        await starter.start(one)
    clock.by = 60.0
    assert await starter.start(one)


async def test_one_tenants_agents_never_take_the_room_another_needs_to_start(kit):
    await kit.register(agent_id=SECOND_AGENT, client_id=SECOND_CLIENT, caller="host-only")
    await kit.register(
        tenant_id=OTHER_TENANT, agent_id=OTHER_AGENT, client_id=OTHER_CLIENT, caller="host-only"
    )
    starter = kit.make_starter()
    starter._starts = ClientWindow(60, max_clients=1)  # as if one agent filled a tenant's room
    assert await starter.start(run_token())
    with pytest.raises(TooManyStartsError):
        await starter.start(run_token(**of(SECOND_AGENT, SECOND_CLIENT)))
    stranger = of(OTHER_AGENT, OTHER_CLIENT, mute_tenant=OTHER_TENANT)
    assert await starter.start(run_token(**stranger))


async def test_nobody_spends_an_agents_starts_without_its_token(kit):
    starter = kit.make_starter(starts_per_minute=1)
    for wrong in (token(), "rubbish", run_token(iss="https://elsewhere.test.invalid")):
        for _ in range(3):
            await not_started(kit, wrong, starter)
    assert await starter.start(run_token())


async def test_a_refused_start_counts_too_so_a_loop_costs_nothing_behind_the_copy(kit):
    starter = kit.make_starter(starts_per_minute=2)
    for _ in range(2):
        assert await not_started(kit, run_token(scope="openid"), starter) == "insufficient_scope"
    with pytest.raises(TooManyStartsError):
        await starter.start(run_token(scope="openid"))


async def test_the_entry_says_slow_down_and_when(kit):
    starter = kit.make_starter(starts_per_minute=1)
    assert (await send(kit, starter=starter, headers=bearer())).status_code == 200
    answer = await send(kit, starter=starter, headers=bearer())
    assert (answer.status_code, answer.json()) == (429, {"error": "slow_down"})
    assert answer.headers["retry-after"] == "60" and answer.headers["cache-control"] == "no-store"


async def test_a_run_ends_and_no_context_outlives_it(kit):
    handle = (await kit.make_starter(lifetime_s=100).start(run_token())).handle
    now = int(time.time())
    fresh = token(iat=now, exp=now + 300)
    kit.clock.by = 60
    issued = await kit.issuer.exchange(fresh, handle)
    assert 1 <= issued.expires_in <= 40
    assert (await kit.issuer.exchange(fresh)).expires_in == 120
    kit.clock.by = 101
    assert await not_exchanged(kit, fresh, handle) == "run_expired"


async def test_an_issuer_with_no_run_store_takes_no_handle(kit):
    handle = (await kit.starter.start(run_token())).handle
    plain = ContextIssuer(kit.issuer._verifier, kit.registry, kit.is_active, kit.signer)
    with pytest.raises(ExchangeRefused) as why:
        await plain.exchange(token(), handle)
    assert why.value.reason == "runs_not_taken"


async def test_a_run_store_that_is_down_signs_nothing(kit):
    handle = (await kit.starter.start(run_token())).handle

    class Down:
        def scoped(self, scope):
            raise ConnectionError("the run store is down")

    kit.issuer._runs = Down()
    with pytest.raises(IssuerUnavailableError):
        await kit.issuer.exchange(token(), handle)
    assert (await kit.issuer.exchange(token())).context  # a call in no run needs none


@pytest.mark.parametrize(("ahead", "signs"), [(25, True), (45, False)])
async def test_a_run_started_by_a_copy_whose_clock_is_ahead(kit, ahead, signs):
    """Within the verifier's skew it is signed exactly as noted; past it, nothing is."""
    kit.clock.by = ahead
    handle = (await kit.starter.start(run_token(exp=int(time.time()) + 300))).handle
    [run] = kit.runs._runs.values()
    kit.clock.by = 0
    if signs:
        assert await run_in(kit, token(), handle) == (run.run_id, run.started_at)
    else:
        with pytest.raises(IssuerUnavailableError):
            await kit.issuer.exchange(token(), handle)


# --------------------------------------------------------------------------- limits


async def test_only_so_many_runs_live_at_once_and_none_is_dropped_for_a_new_one(kit):
    await kit.register(agent_id=SECOND_AGENT, client_id=SECOND_CLIENT, caller="host-only")
    starter = kit.make_starter(max_per_agent=2, max_per_tenant=3, lifetime_s=60)
    colleague = of(SECOND_AGENT, SECOND_CLIENT)
    first = (await starter.start(run_token())).handle
    await starter.start(run_token())
    with pytest.raises(TooManyRunsError):  # the agent's limit
        await starter.start(run_token())
    await starter.start(run_token(**colleague))
    with pytest.raises(TooManyRunsError):  # the tenant's
        await starter.start(run_token(**colleague))
    assert await run_in(kit, token(), first)
    kit.clock.by = 61  # all expired: their room is free, and they are cleared away
    await starter.start(run_token())
    assert len(kit.runs._runs) == 1


# --------------------------------------------------------------------------- the logs


async def test_a_handle_is_logged_only_as_its_hash(kit, caplog):
    with caplog.at_level(logging.DEBUG):
        handle = (await kit.starter.start(run_token())).handle
        await kit.issuer.exchange(token(), handle)
        await kit.register(agent_id=SECOND_AGENT, client_id=SECOND_CLIENT, caller="host-only")
        await not_exchanged(kit, token(**of(SECOND_AGENT, SECOND_CLIENT)), handle)
        refused = run_token(scope="openid")
        await not_started(kit, refused)
    assert handle not in caplog.text and handle_hash(handle) in caplog.text
    assert refused not in caplog.text and token() not in caplog.text


# --------------------------------------------------------------------------- over HTTP


async def send(kit, *, headers=None, method="POST", url=wire.RUN_PATH, starter=None, **kw):
    app = create_run_start_app(starter or kit.starter)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://runs.test") as client:
        return await client.request(method, url, headers=headers, **kw)


def bearer(value=None):
    return {"Authorization": f"Bearer {value or run_token()}"}


async def test_the_entry_answers_with_a_handle_and_its_life_and_nothing_more(kit):
    response = await send(kit, headers=bearer())
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"run_handle", "expires_in"}
    assert await run_in(kit, token(), response.json()["run_handle"])


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer a b"},
        [("Authorization", "Bearer one"), ("Authorization", "Bearer two")],
        {"Authorization": "Bearer rubbish"},
    ],
    ids=["none", "no token", "another scheme", "a space", "two", "rubbish"],
)
async def test_without_one_good_bearer_token_it_is_401(kit, headers):
    response = await send(kit, headers=headers)
    assert (response.status_code, response.json()) == (401, {"error": "invalid_token"})
    assert response.headers["www-authenticate"].startswith("Bearer")
    assert kit.runs._runs == {}


async def test_two_good_tokens_are_still_refused(kit):
    twice = [("Authorization", f"Bearer {run_token()}"), ("Authorization", "Bearer x")]
    assert (await send(kit, headers=twice)).status_code == 401 and kit.runs._runs == {}


async def test_every_refusal_of_a_token_reads_the_same(kit):
    answers = set()
    for sent in (token(), run_token(scope="openid"), run_token(mute_agent=OTHER_AGENT), "x.y.z"):
        response = await send(kit, headers=bearer(sent))
        answers.add((response.status_code, response.text, response.headers["www-authenticate"]))
    assert len(answers) == 1


@pytest.mark.parametrize(
    "more",
    [
        {"content": b"{}"},
        {"content": b"x"},
        {"data": {"run_id": "run_mine"}},
        {"json": {"agent_id": OTHER_AGENT}},
        {"params": {"lifetime": "99"}},
        {"params": {"tenant_id": OTHER_TENANT}},
    ],
    ids=str,
)
async def test_nothing_else_is_taken_with_the_token(kit, more):
    response = await send(kit, headers=bearer(), **more)
    assert (response.status_code, response.json()) == (400, {"error": "invalid_request"})
    assert kit.runs._runs == {}


async def test_a_token_in_the_url_is_not_read(kit):
    response = await send(kit, params={"access_token": run_token()})
    assert response.status_code == 401 and kit.runs._runs == {}


async def test_there_is_one_route_and_no_other(kit):
    assert (await send(kit, method="GET", headers=bearer())).status_code == 405
    for url in (wire.TOKEN_PATH, "/", "/docs", "/openapi.json", "/runs/x"):
        assert (await send(kit, url=url, headers=bearer())).status_code == 404, url
    transport = httpx.ASGITransport(app=_exchange_app(kit))
    async with httpx.AsyncClient(transport=transport, base_url="https://issuer.test") as client:
        assert (await client.post(wire.RUN_PATH, headers=bearer())).status_code == 404


def _exchange_app(kit):
    from test_m8_04_issuer import ISSUER_ID, MCP_CLIENT, MCP_KEYS

    from guardrail_engine.issuer.adapters.http_app import create_issuer_app
    from guardrail_engine.signing.adapters.client_assertion import ClientAssertionVerifier

    return create_issuer_app(
        kit.issuer, ClientAssertionVerifier(MCP_CLIENT, ISSUER_ID, Jwks(MCP_KEYS))
    )


async def test_too_many_runs_is_429_and_unavailable_is_503(kit):
    starter = kit.make_starter(max_per_agent=1)
    assert (await send(kit, starter=starter, headers=bearer())).status_code == 200
    full = await send(kit, starter=starter, headers=bearer())
    assert (full.status_code, full.json()) == (429, {"error": "too_many_runs"})
    kit.directory_down = True
    down = await send(kit, headers=bearer())
    assert (down.status_code, down.json()) == (503, {"error": "temporarily_unavailable"})


async def test_the_exchange_takes_the_handle_as_one_more_parameter(kit):
    handle = (await kit.starter.start(run_token())).handle
    sent = {**form(subject_token=token()), wire.RUN_HANDLE_PARAMETER: handle}
    answer = await post(kit, sent)
    assert answer.status_code == 200
    verified = kit.contexts.verify(answer.json()["access_token"])
    assert verified.run_id is not None and verified.agent_id == AGENT
    for wrong in ("", "nonsense", wire.RUN_HANDLE_PREFIX + "B" * 43):
        refused = await post(kit, {**sent, wire.RUN_HANDLE_PARAMETER: wrong})
        assert (refused.status_code, refused.json()) == (400, {"error": "invalid_request"})
    twice = urlencode(sent) + f"&{wire.RUN_HANDLE_PARAMETER}={handle}"
    assert (await post(kit, content=twice)).status_code == 400
    extra = await post(kit, {**sent, "run_id": "run_mine"})
    assert extra.status_code == 400
