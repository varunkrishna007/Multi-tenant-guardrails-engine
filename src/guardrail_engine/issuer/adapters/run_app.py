"""The context issuer's **second** application: one route, ``POST /runs``, by which an agent's
host code starts a run (M8-04 step 6).

**This one agents can reach**, so it is not part of the exchange's application: serve it on its
own listener, over TLS, behind the edge's limits. **It is off unless a deployment builds and
serves it**; nothing does so by default.

The request is the run-start access token in one ``Authorization: Bearer`` header, and **at most
one JSON member, ``end_user``** (M6-04 step 5): the host's id of the person the run is for,
``[A-Za-z0-9._~-]{1,128}``. No query; any other body is refused. Answers (all
``Cache-Control: no-store``):

* 200: ``run_handle`` and ``expires_in``;
* 400 ``invalid_request``: a query, a body that isn't ``{"end_user": "<id>"}``, or an
  ``end_user`` this issuer holds no key for;
* 401 ``invalid_token``: no token, or one that starts no run. No answer says why;
* 429 ``slow_down``, with ``Retry-After``: this copy has started as many runs for the agent as
  it does in a minute;
* 429 ``too_many_runs``: the agent or its tenant has as many live runs as it may;
* 503 ``temporarily_unavailable``: the registry, the directory, the run store or the agent
  tokens' keys can't be used.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from guardrail_engine.issuer import wire
from guardrail_engine.issuer.end_users import is_end_user_id
from guardrail_engine.issuer.model import TooManyRunsError
from guardrail_engine.issuer.runs import RunStarter, RunStartRefused, TooManyStartsError
from guardrail_engine.issuer.service import IssuerUnavailableError

_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _error(status: int, code: str, challenge: str | None = None) -> JSONResponse:
    headers = {**_HEADERS, **({"WWW-Authenticate": challenge} if challenge else {})}
    return JSONResponse({"error": code}, status_code=status, headers=headers)


def _end_user(body: bytes) -> tuple[bool, str | None]:
    """``(taken, end_user)``: the ``end_user`` member of the body, None if there is no body. Not
    taken: a body a run start doesn't take."""
    if not body:
        return True, None
    try:
        doc = json.loads(body)
    except ValueError:
        return False, None
    if not isinstance(doc, dict) or set(doc) != wire.RUN_START_MEMBERS:
        return False, None
    found = doc["end_user"]
    return (True, found) if is_end_user_id(found) else (False, None)


def create_run_start_app(starter: RunStarter) -> FastAPI:
    app = FastAPI(title="Run start", docs_url=None, redoc_url=None, openapi_url=None)

    @app.post(wire.RUN_PATH)
    async def start(request: Request) -> Any:
        sent = request.headers.getlist("authorization")
        if not sent:
            return _error(401, "invalid_token", "Bearer")
        refused = _error(401, "invalid_token", 'Bearer error="invalid_token"')
        scheme, _, token = sent[0].partition(" ")
        if len(sent) != 1 or scheme.lower() != "bearer" or not token or " " in token:
            return refused
        if request.url.query:
            return _error(400, "invalid_request")
        body = b""
        async for chunk in request.stream():  # at most a small body is held
            body += chunk
            if len(body) > wire.MAX_RUN_START_BODY_BYTES:
                return _error(400, "invalid_request")
        taken, end_user = _end_user(body)
        if not taken or (end_user is not None and not starter.takes_end_users):
            return _error(400, "invalid_request")
        try:
            started = await starter.start(token, end_user)
        except RunStartRefused:
            return refused
        except TooManyStartsError:
            answer = _error(429, "slow_down")
            answer.headers["Retry-After"] = "60"
            return answer
        except TooManyRunsError:
            return _error(429, "too_many_runs")
        except IssuerUnavailableError:
            return _error(503, "temporarily_unavailable")
        return JSONResponse(
            {"run_handle": started.handle, "expires_in": started.expires_in}, headers=_HEADERS
        )

    return app


__all__ = ["create_run_start_app"]
