"""A ``DecisionModel`` over any OpenAI-compatible chat completions endpoint (vLLM, for one).

    config = OpenAICompatConfig(base_url="http://127.0.0.1:8000/v1", model="alpie-seed-9b")
    async with OpenAICompatDecisionModel(config) as model:
        result = await model.decide(input, questions)

An open model has no Decisions API: it answers one prompt, not one input with many questions.
So this adapter turns the port's ``decide(input, questions)`` into one chat request **per
question**, and reads each question's probability from the model's next-token distribution.

How a question is asked
-----------------------

* **Same prefix, question last.** Every request of one ``decide`` call carries the identical
  rendered ``input`` first and that question's text last, so a server with prefix caching
  (``vllm serve --enable-prefix-caching``) prefills the input once and re-uses it for the
  other questions. The server sees nothing else of the engine: no key, no tenant.
* **One word, no thinking.** The prompt ends by asking for one word, yes or no. The request
  sets ``max_tokens`` 1, ``temperature`` 0, ``logprobs`` on, ``top_logprobs`` 20 and
  ``chat_template_kwargs: {"enable_thinking": false}`` (a model whose template has no such
  switch ignores it). The model's own chat template is applied by the server: what it adds
  (an identity system prompt, say) is part of what is measured. ``system_prompt`` sets one
  of our own instead.
* **The probability.** Over the first generated token's ``top_logprobs``, the mass on the
  yes variants (``yes``, ``Yes``, `` YES``...: the token's text stripped of spaces and casefolded)
  and on the no variants are summed. ``P(yes) = p_yes / (p_yes + p_no)``. If neither
  appears among the top tokens, the question has **no answer** (``AnswerProblem``, kind
  ``missing``): the engine then applies the rule's fail mode, as it does for any unusable answer.
  Nothing is guessed. A response without ``logprobs`` is treated the same way. So is one whose
  yes and no mass together is below ``min_mass`` (default 0, off): when the model's own
  preference is for some other word, the ratio of what is left of yes and no says little.
* **Clamped to the port's range.** A ``noul`` answer lies in ``[0.01, 0.99]`` (the Decisions
  API's range). The engine therefore sees ``P(yes)`` clamped to it. The unclamped value, and
  the yes and no mass, go to ``on_call`` (below), for a comparison that needs the ties
  at the ends to be broken.

Results
-------

========================================  ==========================================
Outcome                                   Result
========================================  ==========================================
every question answered or unanswerable   ``Answered`` via the shared ``parse_response``
                                          (``usage`` is the sum over the requests)
request not valid Unicode                 ``Failed(OTHER)``
estimated size over the context limit     ``Failed(LIMIT_EXCEEDED)``
400 naming the context length             ``Failed(LIMIT_EXCEEDED)``
other 400, 404, any other status          ``Failed(OTHER)``
401, 403                                  ``Failed(AUTH)``
408, or a transport timeout, or the       ``Failed(TIMEOUT)``
per-request ``timeout_s``
429                                       ``Failed(RATE_LIMITED)``
5xx, or a connection error                ``Failed(UNAVAILABLE)``
========================================  ==========================================

If any one request of a call fails, the whole call is ``Failed`` with the most serious kind
among them (the gateway retries a call as a whole). The server's error text is never kept:
messages carry a status code or an exception class name only. Choice and score questions are
not supported: they come back as unanswerable (``missing``), and their rules resolve by fail
mode (a router or scorer never acts on its own, so that loosens nothing).

Concurrency: at most ``max_concurrency`` requests are in flight from one adapter, however many
``decide`` calls run at once. Each request has the ``timeout_s`` deadline, on top of the
gateway's own budget for the whole call, which cancels it.

``on_call`` receives a :class:`CallInfo` for every ``decide`` call that reached the server,
however it ended: per request, its latency, token counts, the unclamped ``P(yes)`` and the
status. Numbers, rule keys and codes only: no content and no server text.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from guardrail_engine.decision.limits import (
    NOUL_MAX,
    NOUL_MIN,
    DecisionLimitError,
    validate_request,
)
from guardrail_engine.decision.port import DecisionResult, Failed, FailureKind
from guardrail_engine.decision.response import parse_response
from guardrail_engine.decision.types import NoulQuestion, Question

DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
DEFAULT_TIMEOUT_S = 8.0
DEFAULT_MAX_CONCURRENCY = 8
DEFAULT_TOP_LOGPROBS = 20

logger = logging.getLogger(__name__)

_YES = frozenset({"yes"})
_NO = frozenset({"no"})
_MARKERS = " \t\r\nĠ▁"
"""Whitespace and the space markers of byte-level BPE (``Ġ``) and SentencePiece (``▁``) tokens."""
_CONTEXT_WORDING = re.compile(
    r"context length|context window|too long|max_model_len", re.IGNORECASE
)

_SEVERITY = (
    FailureKind.AUTH,
    FailureKind.RATE_LIMITED,
    FailureKind.TIMEOUT,
    FailureKind.UNAVAILABLE,
    FailureKind.LIMIT_EXCEEDED,
    FailureKind.OTHER,
)
"""Failure kinds, most serious first: the kind a call with several failed requests reports."""


@dataclass(frozen=True)
class OpenAICompatConfig:
    model: str
    """The name the server serves the model under (``--served-model-name``)."""
    base_url: str = DEFAULT_BASE_URL
    """The endpoint's base, including ``/v1``. No API key is sent."""
    timeout_s: float = DEFAULT_TIMEOUT_S
    """The deadline of one request."""
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    """The most requests in flight from one adapter."""
    top_logprobs: int = DEFAULT_TOP_LOGPROBS
    system_prompt: str | None = None
    """A system message of our own. None sends none, so the model's chat template decides."""
    enable_thinking: bool = False
    min_mass: float = 0.0
    """The least probability the yes and no tokens together must hold among the top ones for the
    reply to count as an answer. Below it the question has no answer (``no_yes_no_token``). 0
    accepts any reply that has either token."""

    def __post_init__(self) -> None:
        if not self.model:
            raise ValueError("model is empty")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        if not (math.isfinite(self.timeout_s) and self.timeout_s > 0):
            raise ValueError(f"timeout_s must be > 0, got {self.timeout_s!r}")
        if isinstance(self.min_mass, bool) or not (
            isinstance(self.min_mass, int | float) and 0.0 <= self.min_mass < 1.0
        ):
            raise ValueError(f"min_mass must be at least 0 and below 1, got {self.min_mass!r}")
        for name in ("max_concurrency", "top_logprobs"):
            value = getattr(self, name)
            if isinstance(value, bool) or not (isinstance(value, int) and value >= 1):
                raise ValueError(f"{name} must be a whole number >= 1, got {value!r}")


@dataclass(frozen=True)
class QuestionCall:
    """What one question's request came to. Numbers, a rule key and codes: never content."""

    key: str
    status: int | None = None
    """The HTTP status, None if no response came."""
    latency_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    """Prompt tokens the server took from its prefix cache, when it says."""
    p_yes: float | None = None
    """``P(yes)`` before the clamp to the port's range, None if there was none."""
    yes_no_mass: float | None = None
    """The summed probability of the yes and no tokens among the top ones."""
    problem: str | None = None
    """``no_yes_no_token``, ``no_logprobs`` or ``unsupported_question_type`` when the question
    has no answer."""
    failure: str | None = None
    """The failure kind's value when the request failed."""

    def as_dict(self) -> dict[str, Any]:
        out = {
            "key": self.key, "status": self.status, "latency_ms": self.latency_ms,
            "prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
            "cached_tokens": self.cached_tokens, "p_yes": self.p_yes,
            "yes_no_mass": self.yes_no_mass, "problem": self.problem, "failure": self.failure,
        }  # fmt: skip
        return {k: v for k, v in out.items() if v is not None}


@dataclass(frozen=True)
class CallInfo:
    """One ``decide`` call, as the server saw it."""

    outcome: str
    """``answered``, ``failed:<kind>`` or ``cancelled``."""
    total_ms: float
    questions: tuple[QuestionCall, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "total_ms": self.total_ms,
            "questions": [q.as_dict() for q in self.questions],
        }


# ---------------------------------------------------------------------------- the prompt


def build_prompt(input: str, question: NoulQuestion) -> str:
    """The user message: the rendered ``input`` verbatim and first, then the question. Two
    questions about one input share every character up to the question."""
    parts = ["---", f"Question: {question.instructions}"]
    if question.criteria is not None:
        parts.append(f'Answer "yes" if: {question.criteria.true_description}')
        parts.append(f'Answer "no" if: {question.criteria.false_description}')
    parts.append("Reply with exactly one word: yes or no.")
    return f"{input}\n\n" + "\n".join(parts)


def build_request(config: OpenAICompatConfig, input: str, question: NoulQuestion) -> dict[str, Any]:
    messages: list[dict[str, str]] = []
    if config.system_prompt is not None:
        messages.append({"role": "system", "content": config.system_prompt})
    messages.append({"role": "user", "content": build_prompt(input, question)})
    return {
        "model": config.model,
        "messages": messages,
        "max_tokens": 1,
        "temperature": 0,
        "logprobs": True,
        "top_logprobs": config.top_logprobs,
        "chat_template_kwargs": {"enable_thinking": config.enable_thinking},
        "stream": False,
    }


# ---------------------------------------------------------------------------- parsing


def yes_no_mass(top_logprobs: Sequence[Any]) -> tuple[float, float] | None:
    """The probability mass on the yes variants and on the no variants among a token's top
    alternatives, or None if the list is malformed. A token seen twice counts once."""
    seen: dict[str, float] = {}
    for entry in top_logprobs:
        if not isinstance(entry, Mapping):
            return None
        token, logprob = entry.get("token"), entry.get("logprob")
        if not isinstance(token, str) or isinstance(logprob, bool):
            return None
        if not isinstance(logprob, int | float):
            return None
        try:
            value = float(logprob)
        except OverflowError:  # a whole number too large for a float
            return None
        if math.isnan(value):
            return None
        seen[token] = max(seen.get(token, -math.inf), value)
    p_yes = p_no = 0.0
    for token, logprob in seen.items():
        word = token.strip(_MARKERS).casefold()
        p = math.exp(min(logprob, 0.0)) if logprob > -745 else 0.0
        if word in _YES:
            p_yes += p
        elif word in _NO:
            p_no += p
    return p_yes, p_no


def yes_over_both(
    p_yes: float, p_no: float, min_mass: float = 0.0
) -> tuple[float | None, float | None, str | None]:
    """``(P(yes), mass, problem)`` from the yes and the no mass: no answer if there is none of
    either, or if together they are below ``min_mass``."""
    mass = p_yes + p_no
    if mass <= 0.0:
        return None, 0.0, "no_yes_no_token"
    if mass < min_mass:
        return None, mass, "no_yes_no_token"
    return p_yes / mass, mass, None


def read_probability(
    body: Any, min_mass: float = 0.0
) -> tuple[float | None, float | None, str | None]:
    """``(P(yes), yes-and-no mass, problem)`` from a 200 response body. Exactly one of the
    first and the last is None."""
    try:
        top = body["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
    except (KeyError, IndexError, TypeError):
        return None, None, "no_logprobs"
    if not isinstance(top, list):
        return None, None, "no_logprobs"
    mass = yes_no_mass(top)
    if mass is None:
        return None, None, "no_logprobs"
    return yes_over_both(*mass, min_mass)


def read_usage(body: Any) -> tuple[int | None, int | None, int | None]:
    """``(prompt tokens, completion tokens, cached prompt tokens)`` of a response; None where
    the server did not say."""
    usage = body.get("usage") if isinstance(body, Mapping) else None
    if not isinstance(usage, Mapping):
        return None, None, None

    def count(value: Any) -> int | None:
        return (
            value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
        )

    details = usage.get("prompt_tokens_details")
    cached = count(details.get("cached_tokens")) if isinstance(details, Mapping) else None
    return count(usage.get("prompt_tokens")), count(usage.get("completion_tokens")), cached


def failure_kind(status: int, content: bytes) -> FailureKind:
    """How an HTTP error maps to a failure kind. Only the status and, for a 400, whether the
    body names the context length are read; the text is never kept."""
    if status in (401, 403):
        return FailureKind.AUTH
    if status == 429:
        return FailureKind.RATE_LIMITED
    if status == 408:
        return FailureKind.TIMEOUT
    if 500 <= status <= 599:
        return FailureKind.UNAVAILABLE
    if status == 400 and _CONTEXT_WORDING.search(content[:4096].decode("utf-8", "replace")):
        return FailureKind.LIMIT_EXCEEDED
    return FailureKind.OTHER


def clamp(p: float) -> float:
    return min(max(p, NOUL_MIN), NOUL_MAX)


# ---------------------------------------------------------------------------- the adapter


class OpenAICompatDecisionModel:
    """``DecisionModel`` over an OpenAI-compatible chat completions server. Safe for
    concurrent tasks."""

    def __init__(
        self,
        config: OpenAICompatConfig,
        *,
        client: httpx.AsyncClient | None = None,
        on_call: Callable[[CallInfo], None] | None = None,
    ) -> None:
        """``client`` replaces the adapter's own (a test's, over ``httpx.MockTransport``); it
        is borrowed and never closed. ``on_call`` is called once per ``decide`` call that
        reached the server; it must be synchronous and quick, and what it raises is logged
        and ignored."""
        self._config = config
        self._on_call = on_call
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=config.timeout_s,
            limits=httpx.Limits(
                max_connections=config.max_concurrency,
                max_keepalive_connections=config.max_concurrency,
            ),
        )
        self._url = f"{config.base_url.rstrip('/')}/chat/completions"
        self._slots = asyncio.Semaphore(config.max_concurrency)

    @property
    def model_id(self) -> str:
        return self._config.model

    def __repr__(self) -> str:
        return f"OpenAICompatDecisionModel(model={self._config.model!r}, url={self._url!r})"

    async def __aenter__(self) -> OpenAICompatDecisionModel:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def decide(self, input: str, questions: Mapping[str, Question]) -> DecisionResult:
        questions = dict(questions)
        try:
            validate_request(input, questions)
        except DecisionLimitError as e:
            return Failed(kind=FailureKind.LIMIT_EXCEEDED, message=e.reason, key=e.key)
        started = time.perf_counter()
        outcome = "cancelled"  # stays so if cancellation propagates (the gateway's deadline)
        calls: list[QuestionCall] = []
        try:
            results = await asyncio.gather(
                *(self._ask(input, key, q) for key, q in questions.items())
            )
            calls = [call for call, _ in results]
            failures = [kind for _, kind in results if kind is not None]
            if failures:
                kind = next(k for k in _SEVERITY if k in failures)
                outcome = f"failed:{kind.value}"
                return Failed(kind=kind, message=f"{len(failures)} of {len(calls)} requests failed")
            outcome = "answered"
            return self._result(questions, calls)
        finally:
            self._report(
                CallInfo(outcome, round((time.perf_counter() - started) * 1000, 2), tuple(calls))
            )

    def _result(
        self, questions: Mapping[str, Question], calls: Sequence[QuestionCall]
    ) -> DecisionResult:
        answers: dict[str, Any] = {}
        for call in calls:
            if call.p_yes is not None:
                p = clamp(call.p_yes)
                answers[call.key] = {"type": "noul", "noul": p, "confidence": max(p, 1.0 - p)}
        body: dict[str, Any] = {"answers": answers}
        if all(c.prompt_tokens is not None and c.completion_tokens is not None for c in calls):
            body["usage"] = {
                "total_input_tokens": sum(c.prompt_tokens or 0 for c in calls),
                "total_output_tokens": sum(c.completion_tokens or 0 for c in calls),
            }
        return parse_response(body, questions)

    async def _ask(
        self, input: str, key: str, question: Question
    ) -> tuple[QuestionCall, FailureKind | None]:
        """One question's request. Never raises for a request or response problem."""
        if not isinstance(question, NoulQuestion):
            return QuestionCall(key, problem="unsupported_question_type"), None
        try:
            # Encode here so content that isn't valid Unicode (a lone surrogate decoded from
            # JSON) fails typed, with no request. The content is never altered.
            content = json.dumps(
                build_request(self._config, input, question), ensure_ascii=False
            ).encode("utf-8")
        except UnicodeEncodeError:
            return QuestionCall(key, failure=FailureKind.OTHER.value), FailureKind.OTHER
        async with self._slots:
            started = time.perf_counter()
            try:
                async with asyncio.timeout(self._config.timeout_s):
                    response = await self._client.post(
                        self._url,
                        content=content,
                        headers={"content-type": "application/json"},
                    )
            except (TimeoutError, httpx.TimeoutException):
                return self._failed(key, started, FailureKind.TIMEOUT), FailureKind.TIMEOUT
            except httpx.TransportError:
                return self._failed(key, started, FailureKind.UNAVAILABLE), FailureKind.UNAVAILABLE
            except Exception as e:  # the port promises a result, not an exception
                if isinstance(e, asyncio.CancelledError):
                    raise
                return self._failed(key, started, FailureKind.OTHER), FailureKind.OTHER
        latency = round((time.perf_counter() - started) * 1000, 2)
        if response.status_code != 200:
            kind = failure_kind(response.status_code, response.content)
            call = QuestionCall(
                key, status=response.status_code, latency_ms=latency, failure=kind.value
            )
            return call, kind
        try:
            parsed = json.loads(response.content)
        except (ValueError, RecursionError):
            call = QuestionCall(
                key, status=200, latency_ms=latency, failure=FailureKind.OTHER.value
            )
            return call, FailureKind.OTHER
        p_yes, mass, problem = read_probability(parsed, self._config.min_mass)
        prompt, completion, cached = read_usage(parsed)
        return QuestionCall(
            key, status=200, latency_ms=latency, prompt_tokens=prompt,
            completion_tokens=completion, cached_tokens=cached, p_yes=p_yes,
            yes_no_mass=None if mass is None else round(mass, 6), problem=problem,
        ), None  # fmt: skip

    @staticmethod
    def _failed(key: str, started: float, kind: FailureKind) -> QuestionCall:
        latency = round((time.perf_counter() - started) * 1000, 2)
        return QuestionCall(key, latency_ms=latency, failure=kind.value)

    def _report(self, info: CallInfo) -> None:
        if self._on_call is None:
            return
        try:
            self._on_call(info)
        except Exception:
            logger.exception("on_call hook failed; ignored")
