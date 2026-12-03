"""The "using Mute" skill, served through the MCP skills extension
(``io.modelcontextprotocol/skills``, SEP-2640) (M8-01).

The files are fixed in the package: markdown only, no scripts, no hooks and no
``allowed-tools``. A host treats a skill as untrusted text, and the model decides whether to
follow it: **the skill controls nothing.**

Each entry lists every file of the skill, with its size and the SHA-256 digest of its bytes.
Those come from the same server as the files, so a match shows only that the two agree.

Pure apart from reading the package's own files once.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EXTENSION_ID = "io.modelcontextprotocol/skills"
SKILL_NAME = "using-mute"
SKILL_FILES = ("SKILL.md", "references/wiring.md")
SKILL_URI = f"skill://{SKILL_NAME}/SKILL.md"
MIME_TYPE = "text/markdown"
TTL_MS = 300_000
CACHE_SCOPE = "public"
"""The files are the same for every tenant."""

_ROOT = Path(__file__).resolve().parent / "skills" / SKILL_NAME
_PLAIN_VALUE = re.compile(r"[A-Za-z][^\n]*")


@dataclass(frozen=True, slots=True)
class SkillFile:
    uri: str
    path: str
    """Relative to the skill's directory."""
    data: bytes

    @property
    def text(self) -> str:
        return self.data.decode("utf-8")

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.data).hexdigest()


def frontmatter(text: str) -> dict[str, str]:
    """The skill's YAML frontmatter, for the one shape this package writes: ``key: value`` lines
    with plain values. Anything YAML could read another way is refused, so that the entry is
    identical in content to the file."""
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("SKILL.md must begin with frontmatter")
    out: dict[str, str] = {}
    for line in lines[1 : lines.index("---", 1)]:
        key, sep, value = line.partition(": ")
        if (
            not sep
            or not re.fullmatch(r"[a-z][a-z-]*", key)
            or key in out
            or not _PLAIN_VALUE.fullmatch(value)
            or value != value.strip()
            or ": " in value
            or " #" in value
            or value.endswith(":")
            or value.lower() in {"true", "false", "null", "yes", "no", "on", "off"}
        ):
            raise ValueError("the frontmatter holds a line this reader doesn't take")
        out[key] = value
    return out


def load_files(root: Path = _ROOT) -> dict[str, SkillFile]:
    """The skill's files by URI, in the entry's order."""
    files = {}
    for path in SKILL_FILES:
        uri = f"skill://{SKILL_NAME}/{path}"
        files[uri] = SkillFile(uri, path, (root / path).read_bytes())
    return files


def entry(files: dict[str, SkillFile]) -> dict[str, Any]:
    """The skill's entry, as ``skills/list`` and ``skills/get`` give it."""
    meta = frontmatter(files[SKILL_URI].text)
    if meta.get("name") != SKILL_NAME or not meta.get("description"):
        raise ValueError("SKILL.md must name the skill and describe it")
    return {
        "uri": SKILL_URI,
        "frontmatter": meta,
        "resources": [
            {"uri": f.uri, "digest": f.digest, "size": len(f.data)} for f in files.values()
        ],
    }


def cacheable_result(**members: Any) -> dict[str, Any]:
    """A ``skills/*`` result. The MCP library sends a custom method's result as it is, so the
    members the protocol requires are set here."""
    return {"resultType": "complete", **members, "ttlMs": TTL_MS, "cacheScope": CACHE_SCOPE}


__all__ = [
    "CACHE_SCOPE",
    "EXTENSION_ID",
    "MIME_TYPE",
    "SKILL_NAME",
    "SKILL_URI",
    "TTL_MS",
    "SkillFile",
    "cacheable_result",
    "entry",
    "frontmatter",
    "load_files",
]
