"""Calls between Mute's own parts that carry a credential, or that a credential is judged by
(M8-04): the authorization server's key set and the context issuer."""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

MAX_JWKS_BYTES: Final = 256 * 1024


def check_service_url(url: str, what: str) -> str:
    """``url``, or a :class:`ValueError`: ``https``, or ``http`` to a loopback address, with no
    user, password, query or fragment."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{what} must be an http or https address")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError(f"{what} takes no user, password, query or fragment")
    if parts.scheme == "http" and parts.hostname != "localhost":
        try:
            loopback = ipaddress.ip_address(parts.hostname).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError(f"{what}: plain http is taken only for a loopback address; use https")
    _ = parts.port  # a port that isn't a number raises here
    return url


def service_client(url: str, **limits: Any) -> httpx.AsyncClient:
    """A client for one such service. Over plain ``http`` it ignores the environment's proxy
    settings: with ``HTTP_PROXY`` set and no exemption for loopback, what it sends would go to
    the proxy unencrypted."""
    return httpx.AsyncClient(
        trust_env=urlsplit(url).scheme == "https",
        limits=httpx.Limits(**limits),
        follow_redirects=False,
    )


class HttpJwks:
    """A key set read from ``url``, which comes from configuration, never from a token."""

    def __init__(self, url: str, client: httpx.AsyncClient, *, timeout_s: float = 3.0) -> None:
        self._url = check_service_url(url, "the key set URL")
        self._client = client
        self._timeout_s = timeout_s

    async def fetch(self) -> Mapping[str, Any]:
        response = await self._client.get(
            self._url, timeout=self._timeout_s, follow_redirects=False
        )
        response.raise_for_status()
        if len(response.content) > MAX_JWKS_BYTES:
            raise ValueError("the key set is too large")
        return response.json()


__all__ = ["HttpJwks", "check_service_url", "service_client"]
