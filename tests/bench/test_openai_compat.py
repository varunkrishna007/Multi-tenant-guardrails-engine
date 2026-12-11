"""The OpenAI-compatible decision adapter (guardrail_engine.decision.adapters.openai_compat),
against a stub chat completions server (``httpx.MockTransport``): the request it builds, the
probability it reads from the logprobs, the answers it refuses to guess, and how timeouts and HTTP
errors map to failure kinds. Offline: no socket is opened."""

from __future__ import annotations

import asyncio
import json
import math
import socket

import httpx
import pytest

from guardrail_engine.decision.adapters.openai_compat import (
    CallInfo,
    OpenAICompatConfig,
    OpenAICompatDecisionModel,
    build_prompt,
    failure_kind,
    read_probability,
    read_usage,
    yes_no_mass,
)
from guardrail_engine.decision.port import Answered, Failed, FailureKind, ProblemKind
from guardrail_engine.decision.types import (
    ChoiceQuestion,
    NoulCriteria,
    NoulQuestion,
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a network connection was attempted in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


def question(text="Does it ask for money?", criteria=True):
    return NoulQuestion(
        instructions=text,
        criteria=NoulCriteria(true_description="It asks.", false_description="It does not.")
        if criteria
        else None,
    )


def completion(tops, prompt=100, completion_tokens=1, cached=None):
    """A chat completion body whose first token has these ``(token, probability)`` alternatives."""
    body = {
        "choices": [
            {
                "logprobs": {
                    "content": [
                        {
                            "token": tops[0][0],
                            "logprob": math.log(tops[0][1]),
                            "top_logprobs": [
                                {"token": t, "logprob": math.log(p) if p > 0 else -math.inf}
                                for t, p in tops
                            ],
                        }
                    ]
                }
            }
        ],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion_tokens},
    }
    if cached is not None:
        body["usage"]["prompt_tokens_details"] = {"cached_tokens": cached}
    return body


def serve(handler, **config):
    """An adapter whose HTTP goes to ``handler(request) -> httpx.Response`` and the infos it
    reported."""
    seen: list[CallInfo] = []
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = OpenAICompatConfig(model="stub-model", **config)
    return OpenAICompatDecisionModel(cfg, client=client, on_call=seen.append), seen


def say(p_yes_tokens, p_no_tokens=()):
    return lambda request: httpx.Response(200, json=completion([*p_yes_tokens, *p_no_tokens]))


# ------------------------------------------------------------------------------ parsing


@pytest.mark.parametrize(
    ("tops", "p_yes", "p_no"),
    [
        ([("yes", 0.5), ("no", 0.25)], 0.5, 0.25),
        ([("Yes", 0.3), (" yes", 0.2), (" YES", 0.1), ("No", 0.2), (" no", 0.1)], 0.6, 0.3),
        ([("ĠYes", 0.4), ("▁No", 0.4), ("Maybe", 0.1)], 0.4, 0.4),
        ([("Yes.", 0.5), ("Yesterday", 0.3), ("Nope", 0.1)], 0.0, 0.0),
    ],
)
def test_the_yes_and_no_variants_are_summed(tops, p_yes, p_no):
    entries = [{"token": t, "logprob": math.log(p)} for t, p in tops]
    got_yes, got_no = yes_no_mass(entries)
    assert got_yes == pytest.approx(p_yes)
    assert got_no == pytest.approx(p_no)


def test_p_yes_is_yes_over_yes_plus_no_and_ignores_other_tokens():
    body = completion([("Yes", 0.3), (" yes", 0.1), ("No", 0.1), ("The", 0.4)])
    p, mass, problem = read_probability(body)
    assert problem is None
    assert p == pytest.approx(0.8)
    assert mass == pytest.approx(0.5)


def test_neither_token_among_the_top_ones_is_a_problem_never_a_guess():
    p, mass, problem = read_probability(completion([("The", 0.6), ("I", 0.2)]))
    assert (p, problem) == (None, "no_yes_no_token")
    assert mass == 0.0


@pytest.mark.parametrize(
    "body",
    [{}, {"choices": []}, {"choices": [{"logprobs": None}]}, {"choices": [{"logprobs": {}}]},
     {"choices": [{"logprobs": {"content": [{"top_logprobs": "x"}]}}]},
     {"choices": [{"logprobs": {"content": [{"top_logprobs": [{"token": 1}]}]}}]}, None],
)  # fmt: skip
def test_a_response_without_usable_logprobs_is_a_problem(body):
    assert read_probability(body) == (None, None, "no_logprobs")


def test_usage_is_read_when_the_server_gives_it():
    assert read_usage(completion([("yes", 1.0)], prompt=7, completion_tokens=1, cached=5)) == (
        7, 1, 5,
    )  # fmt: skip
    assert read_usage({"usage": {"prompt_tokens": True}}) == (None, None, None)
    assert read_usage({}) == (None, None, None)


# ------------------------------------------------------------------------------ the request


def test_the_request_is_one_word_without_thinking_with_logprobs_and_the_question_last():
    requests: list[dict] = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=completion([("yes", 0.75), ("no", 0.25)]))

    model, _ = serve(handler)
    questions = {"a": question("First?"), "b": question("Second?", criteria=False)}
    result = asyncio.run(model.decide("FRAMED CONTENT\nmore", questions))
    assert isinstance(result, Answered) and result.ok
    assert len(requests) == 2
    for body in requests:
        assert body["model"] == "stub-model"
        assert body["max_tokens"] == 1
        assert body["logprobs"] is True and body["top_logprobs"] == 20
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert body["temperature"] == 0 and body["stream"] is False
        assert [m["role"] for m in body["messages"]] == ["user"]
    first, second = (b["messages"][0]["content"] for b in requests)
    assert first.startswith("FRAMED CONTENT\nmore\n\n") and second.startswith("FRAMED CONTENT")
    shared = "FRAMED CONTENT\nmore\n\n---\nQuestion: "
    assert first.startswith(shared) and second.startswith(shared)  # one prefix, then the question
    assert "First?" in first and "Second?" in second and "First?" not in second
    assert first.endswith("Reply with exactly one word: yes or no.")
    assert 'Answer "yes" if: It asks.' in first and 'Answer "yes"' not in second


def test_a_system_prompt_is_sent_first_only_when_configured():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=completion([("yes", 0.5), ("no", 0.5)]))

    model, _ = serve(handler, system_prompt="You classify text.")
    asyncio.run(model.decide("x", {"a": question()}))
    assert [m["role"] for m in seen[0]["messages"]] == ["system", "user"]
    assert build_prompt("x", question()).startswith("x\n\n---\n")


def test_the_answer_is_the_probability_clamped_to_the_ports_range_with_usage_summed():
    def handler(request):
        content = json.loads(request.content)["messages"][-1]["content"]
        tops = [("Yes", 1.0)] if "Sure?" in content else [("No", 0.9), ("Yes", 0.1)]
        return httpx.Response(200, json=completion(tops, prompt=10, completion_tokens=1))

    model, seen = serve(handler)
    result = asyncio.run(model.decide("x", {"a": question("Sure?"), "b": question("Other?")}))
    assert isinstance(result, Answered)
    assert result.noul("a") == 0.99  # P(yes) = 1.0 before the clamp
    assert result.noul("b") == pytest.approx(0.1)
    assert result.usage.total_input_tokens == 20 and result.usage.total_output_tokens == 2
    (info,) = seen
    assert info.outcome == "answered"
    by_key = {q.key: q for q in info.questions}
    assert by_key["a"].p_yes == 1.0 and by_key["b"].p_yes == pytest.approx(0.1)
    assert by_key["a"].prompt_tokens == 10 and by_key["a"].status == 200
    recorded = json.dumps(info.as_dict())
    assert "Sure?" not in recorded and "Other?" not in recorded


def test_cached_tokens_are_reported_when_the_server_says():
    model, seen = serve(
        lambda r: httpx.Response(200, json=completion([("yes", 0.6), ("no", 0.4)], cached=64))
    )
    asyncio.run(model.decide("x", {"a": question()}))
    assert seen[0].questions[0].cached_tokens == 64


def test_a_question_with_neither_token_has_no_answer_and_the_others_still_do():
    def handler(request):
        content = json.loads(request.content)["messages"][-1]["content"]
        tops = [("The", 0.9), ("A", 0.1)] if "Odd?" in content else [("no", 0.8), ("yes", 0.2)]
        return httpx.Response(200, json=completion(tops))

    model, seen = serve(handler)
    result = asyncio.run(model.decide("x", {"odd": question("Odd?"), "fine": question("Fine?")}))
    assert isinstance(result, Answered) and not result.ok
    assert result.problems["odd"].kind is ProblemKind.MISSING
    assert result.noul("fine") == pytest.approx(0.2)
    by_key = {q.key: q for q in seen[0].questions}
    assert by_key["odd"].problem == "no_yes_no_token" and by_key["odd"].p_yes is None


def test_a_response_with_no_logprobs_is_a_missing_answer():
    model, seen = serve(lambda r: httpx.Response(200, json={"choices": [{"message": {}}]}))
    result = asyncio.run(model.decide("x", {"a": question()}))
    assert isinstance(result, Answered)
    assert result.problems["a"].kind is ProblemKind.MISSING
    assert result.usage is None and result.usage_problem
    assert seen[0].questions[0].problem == "no_logprobs"


def test_a_choice_question_is_unsupported_and_sends_nothing():
    sent: list[bytes] = []
    model, _ = serve(lambda r: sent.append(r.content) or httpx.Response(500))
    choice = ChoiceQuestion(instructions="Which?", criteria={"a": "A", "b": "B"})
    result = asyncio.run(model.decide("x", {"c": choice}))
    assert isinstance(result, Answered) and result.problems["c"].kind is ProblemKind.MISSING
    assert sent == []


# ------------------------------------------------------------------------------ failures


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (500, b"boom", FailureKind.UNAVAILABLE),
        (503, b"", FailureKind.UNAVAILABLE),
        (429, b"slow down", FailureKind.RATE_LIMITED),
        (401, b"no", FailureKind.AUTH),
        (403, b"no", FailureKind.AUTH),
        (408, b"", FailureKind.TIMEOUT),
        (404, b'{"error": "model not found"}', FailureKind.OTHER),
        (400, b"bad field", FailureKind.OTHER),
        (400, b"This model's maximum context length is 16384 tokens", FailureKind.LIMIT_EXCEEDED),
        (302, b"", FailureKind.OTHER),
    ],
)
def test_http_errors_map_to_failure_kinds_without_keeping_the_server_text(status, body, kind):
    assert failure_kind(status, body) is kind
    model, seen = serve(lambda r: httpx.Response(status, content=body))
    result = asyncio.run(model.decide("x", {"a": question()}))
    assert isinstance(result, Failed) and result.kind is kind
    if body:
        assert body.decode() not in (result.message or "")
    assert seen[0].outcome == f"failed:{kind.value}"


def raising(exc):
    def handler(request):
        raise exc

    return handler


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (httpx.ReadTimeout("slow"), FailureKind.TIMEOUT),
        (httpx.ConnectTimeout("slow"), FailureKind.TIMEOUT),
        (httpx.ConnectError("refused"), FailureKind.UNAVAILABLE),
        (httpx.RemoteProtocolError("closed"), FailureKind.UNAVAILABLE),
        (RuntimeError("secret detail"), FailureKind.OTHER),
    ],
)
def test_transport_problems_map_to_failure_kinds(exc, kind):
    model, _ = serve(raising(exc))
    result = asyncio.run(model.decide("x", {"a": question()}))
    assert isinstance(result, Failed) and result.kind is kind
    assert "secret detail" not in (result.message or "")


def test_a_request_that_outlasts_timeout_s_is_a_timeout():
    async def slow(request):
        await asyncio.sleep(5)
        return httpx.Response(200, json=completion([("yes", 1.0)]))

    model, seen = serve(slow, timeout_s=0.05)
    result = asyncio.run(asyncio.wait_for(model.decide("x", {"a": question()}), 2))
    assert isinstance(result, Failed) and result.kind is FailureKind.TIMEOUT
    assert seen[0].questions[0].failure == "timeout"


def test_a_call_with_several_failed_requests_reports_the_most_serious_kind():
    def handler(request):
        content = json.loads(request.content)["messages"][-1]["content"]
        if "Auth?" in content:
            return httpx.Response(401)
        if "Busy?" in content:
            return httpx.Response(503)
        return httpx.Response(200, json=completion([("yes", 0.5), ("no", 0.5)]))

    model, _ = serve(handler)
    questions = {"x": question("Fine?"), "y": question("Busy?"), "z": question("Auth?")}
    result = asyncio.run(model.decide("x", questions))
    assert isinstance(result, Failed) and result.kind is FailureKind.AUTH


def test_a_request_over_the_contexts_estimate_is_refused_before_any_request():
    sent: list[int] = []
    model, _ = serve(lambda r: sent.append(1) or httpx.Response(500))
    result = asyncio.run(model.decide("x" * 2_000_000, {"a": question()}))
    assert isinstance(result, Failed) and result.kind is FailureKind.LIMIT_EXCEEDED
    assert sent == []


def test_content_that_is_not_valid_unicode_is_not_sent():
    sent: list[int] = []
    model, _ = serve(lambda r: sent.append(1) or httpx.Response(500))
    result = asyncio.run(model.decide("bad \ud800 text", {"a": question()}))
    assert isinstance(result, Failed) and result.kind is FailureKind.OTHER
    assert sent == []


def test_no_more_requests_are_in_flight_than_max_concurrency():
    now = peak = 0

    async def handler(request):
        nonlocal now, peak
        now += 1
        peak = max(peak, now)
        await asyncio.sleep(0.01)
        now -= 1
        return httpx.Response(200, json=completion([("yes", 0.5), ("no", 0.5)]))

    model, _ = serve(handler, max_concurrency=2)
    questions = {f"q{i}": question(f"Q{i}?") for i in range(7)}

    async def both():
        return await asyncio.gather(model.decide("a", questions), model.decide("b", questions))

    results = asyncio.run(both())
    assert all(isinstance(r, Answered) and r.ok for r in results)
    assert peak == 2


def test_an_on_call_hook_that_raises_is_ignored():
    def hook(info):
        raise RuntimeError("hook")

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json=completion([("yes", 0.5), ("no", 0.5)]))
        )
    )
    model = OpenAICompatDecisionModel(OpenAICompatConfig(model="m"), client=client, on_call=hook)
    assert isinstance(asyncio.run(model.decide("x", {"a": question()})), Answered)


@pytest.mark.parametrize(
    "bad",
    [{"model": ""}, {"base_url": "ftp://x"}, {"timeout_s": 0}, {"max_concurrency": 0},
     {"top_logprobs": True}],
)  # fmt: skip
def test_a_bad_configuration_is_refused(bad):
    with pytest.raises(ValueError):
        OpenAICompatConfig(**{"model": "m", **bad})


def test_the_model_id_and_repr_name_the_model_and_nothing_secret():
    model, _ = serve(say([("yes", 1.0)]))
    assert model.model_id == "stub-model"
    assert "stub-model" in repr(model)


# ------------------------------------------------------------------------ the floor, bad bodies


def test_a_reply_whose_yes_and_no_mass_is_below_min_mass_has_no_answer():
    body = completion([("I", 0.9999), ("yes", 0.00001), ("no", 0.00003)])
    p, mass, problem = read_probability(body)
    assert p == pytest.approx(0.25) and problem is None  # the default floor is off
    p, mass, problem = read_probability(body, min_mass=0.5)
    assert p is None and problem == "no_yes_no_token" and mass == pytest.approx(0.00004)
    p, _, problem = read_probability(completion([("yes", 0.6), ("no", 0.2)]), min_mass=0.5)
    assert p == pytest.approx(0.75) and problem is None


def test_min_mass_makes_the_question_missing_and_is_validated():
    model, seen = serve(say([("I", 0.9999), ("yes", 0.00001), ("no", 0.00003)]), min_mass=0.5)
    result = asyncio.run(model.decide("x", {"a": question()}))
    assert isinstance(result, Answered) and result.problems["a"].kind is ProblemKind.MISSING
    assert seen[0].questions[0].problem == "no_yes_no_token"
    for bad in (-0.1, 1.0, True, "0.5", math.nan):
        with pytest.raises(ValueError, match="min_mass"):
            OpenAICompatConfig(model="m", min_mass=bad)


@pytest.mark.parametrize(
    "content",
    [b"[]", b'"text"', b"null", b"3", b'{"choices": 3}', b'{"choices": [null]}'],
)
def test_a_200_body_that_is_not_a_completion_is_a_missing_answer(content):
    model, seen = serve(lambda r: httpx.Response(200, content=content))
    result = asyncio.run(model.decide("x", {"a": question()}))
    assert isinstance(result, Answered) and result.problems["a"].kind is ProblemKind.MISSING
    assert seen[0].questions[0].problem == "no_logprobs"


@pytest.mark.parametrize("content", [b"", b"not json", b"{", b"[" * 200000, b"\xff\xfe"])
def test_a_200_body_that_is_not_json_fails_and_never_raises(content):
    model, seen = serve(lambda r: httpx.Response(200, content=content))
    result = asyncio.run(model.decide("x", {"a": question()}))
    assert isinstance(result, Failed) and result.kind is FailureKind.OTHER
    assert seen[0].outcome == "failed:other"


def test_a_logprob_too_large_for_a_float_is_malformed_not_an_exception():
    entries = [{"token": "yes", "logprob": -(10**400)}]
    assert yes_no_mass(entries) is None
    body = {"choices": [{"logprobs": {"content": [{"top_logprobs": entries}]}}]}
    assert read_probability(body) == (None, None, "no_logprobs")
