"""The signed context the MCP server sends, read from a file **on every call** (M8-01).

The integrator's context issuer writes the file and replaces it before the context expires. The
server holds no signing key and never judges the context: a file it won't read gives an empty
context, which the service answers as ``forbidden``.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from guardrail_engine.guard.context import MAX_TOKEN_CHARS

_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


def read_owner_only(path: Path, max_bytes: int) -> tuple[bytes | None, str | None]:
    """``(what the file holds, None)``, or ``(None, problem)``: a regular file, owned by the
    user running the server, owner-only, not a symbolic link, of at most ``max_bytes``. The
    problem never holds what the file holds."""
    try:
        fd = os.open(path, _FLAGS)
    except OSError:
        return None, "can't be opened (missing, or a symbolic link)"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, "is not a regular file"
        if info.st_uid != os.geteuid():
            return None, "is not owned by the user running this server"
        if info.st_mode & 0o077:
            return None, "is not owner-only (mode 0600)"
        data = os.read(fd, max_bytes + 1)  # one more, to see that there is more
    except OSError:
        return None, "can't be read"
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        return None, f"holds more than {max_bytes} bytes"
    return data, None


def read_context(path: Path) -> tuple[str, str | None]:
    """``(context, None)``, or ``("", problem)``. The file must be a regular file, owned by the
    user running the server, owner-only, not a symbolic link, and hold at most the context's
    character limit (one final newline aside). The problem never holds what the file holds."""
    too_long = f"holds more than {MAX_TOKEN_CHARS} characters"
    data, problem = read_owner_only(path, MAX_TOKEN_CHARS + 2)  # room for a newline
    if data is None:
        return "", too_long if problem and problem.startswith("holds more") else problem
    for ending in (b"\r\n", b"\n"):
        if data.endswith(ending):
            data = data[: -len(ending)]
            break
    if len(data) > MAX_TOKEN_CHARS:
        return "", too_long
    if not data.isascii():
        return "", "doesn't hold a signed context"
    return data.decode("ascii"), None


__all__ = ["read_context", "read_owner_only"]
