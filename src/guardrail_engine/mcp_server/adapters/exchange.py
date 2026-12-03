"""The HTTP server's call to the context issuer (M8-04): the agent's token goes **there and
nowhere else**, to be exchanged for a signed context. The server names no tenant and no agent,
and signs nothing but its own client assertion.

One try, inside about a second of the client's own wait. Anything but the exact answer is a
failure: the check is withheld.
"""

from __future__ import annotations

import asyncio
import logging

import httpx

from guardrail_engine.guard.context import MAX_TOKEN_CHARS
from guardrail_engine.issuer import wire
from guardrail_engine.signing.adapters.client_assertion import (
    ASSERTION_TYPE,
    ClientAssertionSigner,
)

logger = logging.getLogger("guardrail_engine.mcp_server")

DEFAULT_TIMEOUT_S = 1.0
MAX_LIFETIME_S = 600


class ExchangeFailedError(Exception):
    """No context. ``reason`` is a fixed word or a status, never anything of the answer."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"no context from the issuer: {reason}")


class ExchangeClient:
    def __init__(
        self,
        issuer_url: str,
        assertions: ClientAssertionSigner,
        client: httpx.AsyncClient,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        """``issuer_url`` is the issuer's base address (checked by the caller)."""
        self._url = issuer_url.rstrip("/") + wire.TOKEN_PATH
        self._assertions = assertions
        self._client = client
        self._timeout_s = timeout_s

    def __repr__(self) -> str:
        return "ExchangeClient()"

    async def __call__(self, subject_token: str, run_handle: str | None = None) -> tuple[str, int]:
        """``(signed context, seconds it lives)``, or :class:`ExchangeFailedError`. With
        ``run_handle``, the context is for a call of that run."""
        try:
            return await self._exchange(subject_token, run_handle)
        except ExchangeFailedError as exc:
            logger.warning("no context from the issuer (%s)", exc.reason)
            raise

    async def _exchange(self, subject_token: str, run_handle: str | None) -> tuple[str, int]:
        form = {
            "grant_type": wire.GRANT_TYPE,
            "subject_token": subject_token,
            "subject_token_type": wire.SUBJECT_TOKEN_TYPE,
            "requested_token_type": wire.CONTEXT_TOKEN_TYPE,
            "client_id": self._assertions.client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._assertions.assertion(),
        }
        if run_handle is not None:
            form[wire.RUN_HANDLE_PARAMETER] = run_handle
        try:
            async with asyncio.timeout(self._timeout_s):  # the whole exchange, body included
                response = await self._client.post(
                    self._url, data=form, timeout=self._timeout_s, follow_redirects=False
                )
        except Exception as exc:
            raise ExchangeFailedError(type(exc).__name__) from None
        if response.status_code != 200:
            raise ExchangeFailedError(f"status {response.status_code}")
        try:
            body = response.json()
            context = body["access_token"]
            lives = body["expires_in"]
            kind = (body["issued_token_type"], body["token_type"])
        except Exception:
            raise ExchangeFailedError("an answer that isn't the exchange's") from None
        if (
            kind != (wire.CONTEXT_TOKEN_TYPE, wire.NOT_AN_ACCESS_TOKEN)
            or not isinstance(context, str)
            or not context.startswith("v3.")
            or not (len(context) <= MAX_TOKEN_CHARS and context.isascii() and context.isprintable())
            or type(lives) is not int
            or not 0 < lives <= MAX_LIFETIME_S
        ):
            raise ExchangeFailedError("an answer that isn't the exchange's")
        return context, lives


__all__ = ["ExchangeClient", "ExchangeFailedError"]
