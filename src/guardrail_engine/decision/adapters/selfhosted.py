"""A decision model you serve yourself: one call that builds Mute's OpenAI-compatible adapter.

    model = build_selfhosted_model(base_url="http://127.0.0.1:8000/v1", model="alpie-seed-9b")
    engine = await build_engine(settings, verifier=..., tenants=..., model=model)

The Guard Service's local runner (``--model openai-compat``) and an engineer who embeds Mute
build the model through this one function, so both get the same prompts and the same defaults.
Any server that speaks the OpenAI chat completions API and returns token log-probabilities will do
(vLLM does). Nothing is sent to a third party and no API key is read or sent.

The decision layer
------------------

``layer`` picks what is put around each rule question:

* ``"append-tagged"`` (the default) is :class:`LayeredDecisionModel` with
  ``LayerConfig(system="append", layout="tagged")``: a judge role added to the model's own system
  prompt, chat-control markers in the content made plain, and the content inside a random tag the
  content cannot guess. On held-out benchmark rows it cut the share of answers a steering note in
  the content flipped across the shipped threshold from 28% to 2%
  (``docs/alpie-decision-layer.md``).
* ``"off"`` is :class:`OpenAICompatDecisionModel`: the content, then the question, one word back.

**Calibration is off by default.** A calibration is a per-rule pair ``(a, b)`` that rescales the
model's own log-odds. The pairs the benchmark fitted did not carry over to content they were not
fitted on: on a new set of workspace, travel and Slack content, the plain adapter flagged 3 of 175
benign checks (1.7%) and the layer with those pairs flagged 30 (17.1%), though both ranked the
checks equally well (``docs/alpie-sealed-plan.md``). So none ships: fit one on your own traffic,
and check it on traffic you did not fit it on, before you pass it here.

Cost: one request per rule asked, sent together. A server with prefix caching reuses the content
across them.
"""

from __future__ import annotations

import ipaddress
import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from guardrail_engine.decision.adapters.openai_compat import (
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_TIMEOUT_S,
    OpenAICompatConfig,
    OpenAICompatDecisionModel,
)
from guardrail_engine.decision.adapters.openai_compat_layer import (
    LayerConfig,
    LayeredDecisionModel,
)
from guardrail_engine.decision.port import DecisionModel

LAYER_APPEND_TAGGED = "append-tagged"
LAYER_OFF = "off"
LAYERS = (LAYER_APPEND_TAGGED, LAYER_OFF)
DEFAULT_LAYER = LAYER_APPEND_TAGGED
MAX_CALIBRATION_FILE_BYTES = 1_000_000


def is_loopback_host(host: str) -> bool:
    """``localhost``, or an address in 127.0.0.0/8 or ``::1``."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def base_url_problem(url: str) -> str | None:
    """Why ``url`` is not a base URL to send check content to, or None if it is fine: it must be
    ``https://``, or ``http://`` to a loopback host (plain http to another host would send the
    content unencrypted). The text never repeats the URL, which could carry a credential. The
    builder below does not apply this rule (a private network may be yours to trust); the local
    runner does."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port  # raises ValueError on a bad port
    except ValueError:
        return "is not a valid URL"
    if parts.scheme not in ("http", "https") or not host:
        return "must be an https:// or http:// URL with a host"
    if parts.username is not None or parts.password is not None:
        return "must not carry a user name or password"
    if parts.scheme == "http" and not is_loopback_host(host):
        return (
            "over plain http must point at a loopback host (127.0.0.0/8, ::1 or localhost); "
            "use https:// for another host, or open an SSH tunnel to the server"
        )
    return None


class CalibrationFileError(ValueError):
    """A calibration file that can't be used. The message names the file's problem or the rule
    key; it never repeats the file's content."""


def selfhosted_layer_config(
    layer: str, calibration: Mapping[str, tuple[float, float]]
) -> LayerConfig:
    """The :class:`LayerConfig` for a named layer (not ``off``)."""
    if layer == LAYER_APPEND_TAGGED:
        return LayerConfig(system="append", layout="tagged", calibration=dict(calibration))
    raise ValueError(f"layer must be one of {', '.join(LAYERS)}")


def parse_calibration(data: Any) -> dict[str, tuple[float, float]]:
    """Platt pairs per rule from decoded JSON: ``{"rule_key": [a, b], ...}`` (the key ``"*"`` is
    the fallback for a rule with no pair of its own). The benchmark's own file, which holds the
    same mapping under ``"pairs"``, is accepted as it is. Every number is finite and ``a`` is
    above 0, so a calibration never reverses or flattens the model's ranking."""
    if isinstance(data, dict) and isinstance(data.get("pairs"), dict):
        data = data["pairs"]
    if not isinstance(data, dict) or not data:
        raise CalibrationFileError(
            "a calibration is a JSON object of rule keys to [a, b] pairs, with at least one: "
            '{"rule_key": [a, b]}'
        )
    out: dict[str, tuple[float, float]] = {}
    for key, pair in data.items():
        if not key:
            raise CalibrationFileError("a calibration rule key is empty")
        if (
            not isinstance(pair, list | tuple)
            or len(pair) != 2
            or any(isinstance(v, bool) or not isinstance(v, int | float) for v in pair)
        ):
            raise CalibrationFileError(f"the calibration of {key!r} must be two numbers [a, b]")
        a, b = float(pair[0]), float(pair[1])
        if not (math.isfinite(a) and math.isfinite(b)):
            raise CalibrationFileError(f"the calibration of {key!r} must be finite")
        if not a > 0:
            raise CalibrationFileError(f"the calibration of {key!r} needs a > 0")
        out[key] = (a, b)
    return out


def load_calibration_file(path: Path | str) -> dict[str, tuple[float, float]]:
    """Read and check a calibration file (see :func:`parse_calibration`). Raises
    :class:`CalibrationFileError` on a file that is missing, too large, not JSON or not valid."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_CALIBRATION_FILE_BYTES:
            raise CalibrationFileError(
                f"the calibration file is over {MAX_CALIBRATION_FILE_BYTES} bytes"
            )
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise CalibrationFileError("the calibration file can't be read") from None
    except UnicodeDecodeError:
        raise CalibrationFileError("the calibration file is not UTF-8 text") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise CalibrationFileError("the calibration file is not valid JSON") from None
    return parse_calibration(data)


def build_selfhosted_model(
    *,
    base_url: str,
    model: str,
    layer: str = DEFAULT_LAYER,
    calibration: Mapping[str, tuple[float, float]] | None = None,
    min_mass: float = 0.0,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    client: httpx.AsyncClient | None = None,
) -> DecisionModel:
    """A ``DecisionModel`` over an OpenAI-compatible server you run.

    ``base_url`` includes ``/v1`` (``http://127.0.0.1:8000/v1``); ``model`` is the name the server
    serves the model under (vLLM's ``--served-model-name``). Plain ``http`` is refused only by the
    local runner; here it is yours to decide, but the content of every check goes to this address,
    so use ``https`` or a private network you trust.

    ``layer`` is ``"append-tagged"`` (the default) or ``"off"``; see the module text for what
    each is and why calibration is off by default. ``calibration`` (``{rule_key: (a, b)}``)
    needs the layer; passing it with ``"off"`` is an error rather than silently ignored.
    ``min_mass`` is the least share of the first token's probability the yes and no tokens
    together must hold for the answer to count (0, the default, accepts any reply with either
    token); below it the rule's fail mode applies. ``timeout_s`` is one request's deadline and
    ``max_concurrency`` the most requests in flight.

    ``client`` replaces the adapter's own HTTP client (a test's, over ``httpx.MockTransport``); it
    is borrowed and never closed. The model has ``aclose()``, which the engine calls at shutdown.
    Raises ``ValueError`` on an argument that can't be used.
    """
    if layer not in LAYERS:
        raise ValueError(f"layer must be one of {', '.join(LAYERS)}")
    pairs = parse_calibration(dict(calibration)) if calibration else {}
    config = OpenAICompatConfig(
        model=model,
        base_url=base_url,
        timeout_s=timeout_s,
        max_concurrency=max_concurrency,
        min_mass=min_mass,
    )
    if layer == LAYER_OFF:
        if pairs:
            raise ValueError("a calibration needs the decision layer; it is not used with 'off'")
        return OpenAICompatDecisionModel(config, client=client)
    return LayeredDecisionModel(config, selfhosted_layer_config(layer, pairs), client=client)
