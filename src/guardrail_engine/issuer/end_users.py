"""The end user at the issuer (M6-04 step 5, docs/m6-04-end-user.md).

A host-only agent's host code names the person a run is for when it starts the run. **The issuer
never keeps or signs that id.** It makes a **pseudonym** of it, ``HMAC-SHA256(end-user key,
[tenant, id])`` cut to 128 bits, keeps that on the run's row and signs it. The tenant is in the
hash, so one person's pseudonyms don't match across tenants. The guard service sees only the
pseudonym, and holds no key.

**The key's epoch.** After a change of key every pseudonym is new, and the guard would see fresh
people with empty windows. The issuer therefore keeps one row, a short check of its key and the
time that key was put into use (:class:`~guardrail_engine.issuer.model.KeyEpochStore`), and signs
that time (``eks``) beside every pseudonym. A copy that finds the row holding another key's
check writes its own and **moves the time to now**: a change of key, a rollback to an older key
and a rolling update with two keys at once are the same thing, and the guard holds for a window
after the last of them.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from collections.abc import Callable
from typing import Final

from guardrail_engine.issuer.model import KeyEpochStore

logger = logging.getLogger("guardrail_engine.issuer")

END_USER_ID: Final = re.compile(r"[A-Za-z0-9._~-]{1,128}")
"""What a host may call a person: opaque, stable, no personal data in it."""
MIN_KEY_BYTES: Final = 32
EPOCH_REFRESH_S: Final = 10.0
"""A copy reads the key's epoch at most this often."""


def is_end_user_id(value: object) -> bool:
    return isinstance(value, str) and END_USER_ID.fullmatch(value) is not None


class EndUserKeys:
    """The end-user key, its pseudonyms and its epoch. ``key`` is the same on every copy of the
    issuer, and apart from the deployment's other keys."""

    def __init__(
        self,
        key: bytes,
        epochs: KeyEpochStore,
        *,
        clock: Callable[[], float] = time.time,
        refresh_s: float = EPOCH_REFRESH_S,
    ) -> None:
        if len(key) < MIN_KEY_BYTES:
            raise ValueError(f"the end-user key is at least {MIN_KEY_BYTES} bytes")
        self._key = bytes(key)
        self._epochs = epochs
        self._clock = clock
        self._refresh_s = refresh_s
        self._check = hmac.new(self._key, b"mute end-user key check", hashlib.sha256).hexdigest()[
            :8
        ]
        self._cached: tuple[float, str, int] | None = None
        """When the row was read, the key check in it, and its time."""
        self._ours_before = False
        """This copy has written, or found, its own key in the row before."""

    def __repr__(self) -> str:
        return "EndUserKeys()"

    @property
    def key_check(self) -> str:
        """What a run keeps with its pseudonym: which key it was made under."""
        return self._check

    def pseudonym(self, tenant_id: str, end_user: str) -> str:
        """32 hex characters. ``end_user`` is the host's id, and is not kept."""
        message = json.dumps(["end-user", tenant_id, end_user]).encode("utf-8")
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()[:32]

    async def begin(self) -> int:
        """**Before a pseudonym is made** (a run start): put this copy's key into the row if it
        isn't there, so that the time the guard is told is never older than a pseudonym of this
        key. Never cached: a start is rare beside checks, and a flip by another copy must be seen
        by the next one. Returns the row's time (Unix seconds; 0: never changed). Raises what the
        store raises: no run is started without it."""
        now = self._clock()
        since, outcome = await self._epochs.epoch(self._check, int(now))
        if outcome == "changed":
            if self._ours_before:
                logger.error(
                    "two end-user keys are in use: another copy of the issuer holds another key; "
                    "every money call under a limit for each end user is held until one is left"
                )
            else:
                logger.warning(
                    "the end-user key changed: every limit for each end user holds for its "
                    "window from now"
                )
        self._ours_before = True
        self._cached = (now, self._check, since)
        return since

    async def since_for(self, run_key_check: str | None) -> tuple[int, bool]:
        """**At an exchange:** when the end-user key last changed, as the row says, and whether
        the run is **outdated**: its pseudonym was made under another key than the row's (or
        there is no row to say). **Writes nothing**, whichever copy's key made the run's
        pseudonym (``run_key_check``): the row is the platform's, and only a run start moves it.
        A copy that wrote its own key here would sign a new key's pseudonym with an older epoch.
        The guard holds an outdated run's money calls for the rest of its life: its pseudonym's
        windows stop where the new key's begin. Read at most every :data:`EPOCH_REFRESH_S`
        seconds, **and again at once for a run made under a key other than the one last read**.
        With no row: ``(0, True)`` for a run with a key, ``(0, False)`` for one without."""
        now = self._clock()
        cached = self._cached
        if cached is not None and now - cached[0] < self._refresh_s and cached[1] == run_key_check:
            return cached[2], False
        row = await self._epochs.current()
        if row is None:
            return 0, run_key_check is not None
        self._cached = (now, row[0], row[1])
        return row[1], row[0] != run_key_check


__all__ = ["END_USER_ID", "EPOCH_REFRESH_S", "MIN_KEY_BYTES", "EndUserKeys", "is_end_user_id"]
