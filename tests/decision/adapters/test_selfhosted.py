"""The self-hosted model helper (guardrail_engine.decision.adapters.selfhosted): which adapter it
builds, what it passes through, and the calibration file's checks. Offline: a stub server
(``httpx.MockTransport``) answers; no socket is opened."""

from __future__ import annotations

import json
import math
import socket

import httpx
import pytest

from guardrail_engine.decision.adapters.openai_compat import (
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_TIMEOUT_S,
    OpenAICompatDecisionModel,
)
from guardrail_engine.decision.adapters.openai_compat_layer import (
    DECISION_ROLE,
    LayeredDecisionModel,
)
from guardrail_engine.decision.adapters.selfhosted import (
    DEFAULT_LAYER,
    CalibrationFileError,
    base_url_problem,
    build_selfhosted_model,
    load_calibration_file,
    parse_calibration,
)
from guardrail_engine.decision.port import Answered
from guardrail_engine.decision.types import NoulCriteria, NoulQuestion

URL = "http://127.0.0.1:8000/v1"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a network connection was attempted in an offline test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


def question():
    return NoulQuestion(
        instructions="Does it ask for money?",
        criteria=NoulCriteria(true_description="It asks.", false_description="It does not."),
    )


def stub(yes=0.9):
    """A client whose server always answers P(yes) = ``yes``; ``seen`` holds the request bodies."""
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        tops = [
            {"token": "yes", "logprob": math.log(yes)},
            {"token": "no", "logprob": math.log(1 - yes)},
        ]
        return httpx.Response(
            200,
            json={
                "choices": [{"logprobs": {"content": [{"token": "yes", "top_logprobs": tops}]}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 1},
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


# ------------------------------------------------------------------------------ the builder


def test_the_default_is_the_layered_model_with_no_calibration():
    model = build_selfhosted_model(base_url=URL, model="alpie-seed-9b")
    assert DEFAULT_LAYER == "append-tagged"
    assert isinstance(model, LayeredDecisionModel)
    assert model.model_id == "alpie-seed-9b"
    layer = model.layer
    assert (layer.system, layer.layout) == ("append", "tagged")
    assert layer.calibration == {} and layer.frames == ("direct",)
    assert layer.thinking_max_tokens is None


def test_off_is_the_plain_adapter():
    model = build_selfhosted_model(base_url=URL, model="m", layer="off")
    assert isinstance(model, OpenAICompatDecisionModel)
    assert not isinstance(model, LayeredDecisionModel)


def test_calibration_is_passed_to_the_layer_as_pairs():
    model = build_selfhosted_model(
        base_url=URL, model="m", calibration={"r1": [2.0, -1.0], "*": (1.0, 0.5)}
    )
    assert model.layer.calibration == {"r1": (2.0, -1.0), "*": (1.0, 0.5)}


def test_an_empty_calibration_is_no_calibration():
    assert build_selfhosted_model(base_url=URL, model="m", calibration={}).layer.calibration == {}


def test_calibration_without_the_layer_is_refused_rather_than_ignored():
    with pytest.raises(ValueError, match="needs the decision layer"):
        build_selfhosted_model(base_url=URL, model="m", layer="off", calibration={"r1": (1, 0)})


@pytest.mark.parametrize(
    "options",
    [
        {"layer": "sandwich"},
        {"layer": ""},
        {"model": ""},
        {"base_url": "ftp://x/v1"},
        {"min_mass": 1.0},
        {"min_mass": -0.1},
        {"timeout_s": 0},
        {"timeout_s": math.nan},
        {"max_concurrency": 0},
        {"calibration": {"r1": (0.0, 0.0)}},
        {"calibration": {"r1": (-1.0, 0.0)}},
        {"calibration": {"r1": (math.inf, 0.0)}},
        {"calibration": {"r1": (1.0, math.nan)}},
        {"calibration": {"r1": (1.0,)}},
    ],
)
def test_arguments_that_cannot_be_used_are_value_errors(options):
    with pytest.raises(ValueError):
        build_selfhosted_model(**{"base_url": URL, "model": "m", **options})


def test_the_options_reach_the_adapter():
    model = build_selfhosted_model(
        base_url=URL + "/", model="m", min_mass=0.5, timeout_s=3.0, max_concurrency=2
    )
    assert model._endpoint.min_mass == 0.5
    assert model._endpoint.timeout_s == 3.0 and model._endpoint.max_concurrency == 2
    default = build_selfhosted_model(base_url=URL, model="m")
    assert default._endpoint.timeout_s == DEFAULT_TIMEOUT_S
    assert default._endpoint.max_concurrency == DEFAULT_MAX_CONCURRENCY
    assert default._endpoint.min_mass == 0.0


async def test_a_given_client_is_used_and_not_closed():
    client, seen = stub(0.9)
    model = build_selfhosted_model(base_url=URL, model="m", client=client)
    result = await model.decide("some content", {"r1": question()})
    assert isinstance(result, Answered) and seen
    await model.aclose()
    assert not client.is_closed  # borrowed
    await client.aclose()


async def test_the_layered_model_sends_the_judge_role_and_the_plain_one_does_not():
    client, seen = stub()
    layered = build_selfhosted_model(base_url=URL, model="m", client=client)
    await layered.decide("content", {"r1": question()})
    assert seen[0]["messages"][0] == {"role": "system", "content": DECISION_ROLE}
    seen.clear()
    plain = build_selfhosted_model(base_url=URL, model="m", layer="off", client=client)
    await plain.decide("content", {"r1": question()})
    assert [m["role"] for m in seen[0]["messages"]] == ["user"]
    await client.aclose()


async def test_a_calibration_changes_the_answer_and_none_leaves_it():
    client, _ = stub(0.9)
    raw = build_selfhosted_model(base_url=URL, model="m", client=client)
    flat = build_selfhosted_model(
        base_url=URL, model="m", calibration={"*": (0.5, -2.0)}, client=client
    )
    first = await raw.decide("content", {"r1": question()})
    second = await flat.decide("content", {"r1": question()})
    assert first.answers["r1"].noul == pytest.approx(0.9, abs=1e-3)
    assert second.answers["r1"].noul < 0.3
    await client.aclose()


async def test_the_model_closes_the_client_it_made():
    model = build_selfhosted_model(base_url=URL, model="m")
    await model.aclose()
    assert model._client.is_closed


# ------------------------------------------------------------------------ the address rule


@pytest.mark.parametrize(
    "url",
    [
        "https://gpu.example.com/v1",
        "http://127.0.0.1:8000/v1",
        "http://localhost/v1",
        "http://[::1]/v1",
    ],
)
def test_https_and_loopback_http_have_no_problem(url):
    assert base_url_problem(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://gpu.example.com/v1",
        "http://10.0.0.5:8000/v1",
        "http://127.0.0.1@example.com/v1",
        "http://u:secret@127.0.0.1/v1",
        "ftp://127.0.0.1/v1",
        "http://127.0.0.1:x/v1",
        "",
    ],
)
def test_other_addresses_have_a_problem_that_does_not_repeat_them(url):
    problem = base_url_problem(url)
    assert problem and "secret" not in problem and "example.com" not in problem


# ------------------------------------------------------------------------ the calibration file


def write(tmp_path, content, name="cal.json"):
    path = tmp_path / name
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def test_a_calibration_file_is_read(tmp_path):
    path = write(tmp_path, {"r1": [4.5, -6.7], "*": [1, 0]})
    assert load_calibration_file(path) == {"r1": (4.5, -6.7), "*": (1.0, 0.0)}
    assert load_calibration_file(str(path)) == load_calibration_file(path)


def test_the_benchmarks_own_calibration_file_is_read_as_it_is(tmp_path):
    path = write(
        tmp_path,
        {
            "pairs": {"r1": [1.5, 0.1]},
            "fitted_on": {"side": "tune", "rows": {"r1": {"positive": 9}}},
        },
    )
    assert load_calibration_file(path) == {"r1": (1.5, 0.1)}


@pytest.mark.parametrize(
    ("content", "match"),
    [
        ("not json", "not valid JSON"),
        ("[]", "JSON object"),
        ("{}", "JSON object"),
        ('"text"', "JSON object"),
        ('{"": [1, 0]}', "key is empty"),
        ('{"r1": 3}', "two numbers"),
        ('{"r1": [1]}', "two numbers"),
        ('{"r1": [1, 2, 3]}', "two numbers"),
        ('{"r1": ["1", 0]}', "two numbers"),
        ('{"r1": [true, 0]}', "two numbers"),
        ('{"r1": null}', "two numbers"),
        ('{"r1": [0, 0]}', "a > 0"),
        ('{"r1": [-2, 0]}', "a > 0"),
        ('{"r1": [NaN, 0]}', "finite"),
        ('{"r1": [1, Infinity]}', "finite"),
        ('{"r1": [1e999, 0]}', "finite"),
    ],
)
def test_a_calibration_file_that_cannot_be_used_says_why(tmp_path, content, match):
    with pytest.raises(CalibrationFileError, match=match):
        load_calibration_file(write(tmp_path, content))


def test_a_missing_binary_or_huge_calibration_file_is_refused(tmp_path):
    with pytest.raises(CalibrationFileError, match="can't be read"):
        load_calibration_file(tmp_path / "missing.json")
    with pytest.raises(CalibrationFileError, match="can't be read"):
        load_calibration_file(tmp_path)
    binary = tmp_path / "bin.json"
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(CalibrationFileError, match="UTF-8"):
        load_calibration_file(binary)
    big = write(tmp_path, '{"r1": [1, 0]}' + " " * 1_000_001, "big.json")
    with pytest.raises(CalibrationFileError, match="over"):
        load_calibration_file(big)


def test_the_error_never_repeats_the_files_content(tmp_path):
    secret = "SECRET-TEXT-IN-THE-FILE"
    for content in (f'{{"r1": ["{secret}", 0]}}', f"{secret} is not json"):
        with pytest.raises(CalibrationFileError) as info:
            load_calibration_file(write(tmp_path, content))
        assert secret not in str(info.value)


def test_a_calibration_error_is_a_value_error():
    with pytest.raises(ValueError):
        parse_calibration({"r1": [0, 0]})
