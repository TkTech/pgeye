from __future__ import annotations

import re

from psycopg import sql as _pgsql

PROSE = "prose"
SNIPPET = "snippet"


def prose(text: str) -> dict[str, str]:
    """A sentence or two of explanation. Never copyable."""
    return {"kind": PROSE, "text": " ".join(text.split())}


def sql(code: str, *, caption: str = "", caution: str = "") -> dict[str, str]:
    """A SQL snippet the customer runs themselves."""
    return _snippet(code, "sql", caption, caution)


def shell(code: str, *, caption: str = "", caution: str = "") -> dict[str, str]:
    """A shell command, for agent-side and host-side fixes."""
    return _snippet(code, "shell", caption, caution)


def _snippet(code: str, language: str, caption: str, caution: str) -> dict[str, str]:
    """Attach a caption or caution only when the caller supplies one."""
    block = {"kind": SNIPPET, "language": language, "code": code.strip()}
    if caption:
        block["caption"] = caption
    if caution:
        block["caution"] = caution
    return block


def quote_ident(*parts: str) -> str:
    """Quote a (possibly qualified) SQL identifier for a copy-paste snippet, so a
    mixed-case or hostile object name can't fold to the wrong object or inject."""
    return _pgsql.Identifier(*parts).as_string(None)


def quote_literal(value: str) -> str:
    """Quote a string literal for a copy-paste snippet."""
    return _pgsql.Literal(value).as_string(None)


def snippets(blocks: list[dict[str, str]] | None) -> list[dict[str, str]]:
    return [b for b in (blocks or []) if b.get("kind") == SNIPPET]


def with_provider_guidance(blocks: list[dict[str, str]]) -> list[dict[str, str]]:
    """Annotate stored advice at display time so older findings get the guidance too."""
    result = []
    for block in blocks:
        if block.get("kind") == SNIPPET and block.get("language") == "sql":
            setting = re.match(r"ALTER SYSTEM SET ([\w.]+)\s*=", block.get("code", ""), re.I)
            if setting:
                result.append(
                    prose(
                        f"If your role cannot run ALTER SYSTEM, change {setting[1]} in your "
                        "provider's database configuration. Use the value shown in the SQL "
                        "below and follow the provider's instructions for applying the change."
                    )
                )
        result.append(block)
    return result


def render_text(blocks: list[dict[str, str]] | None) -> str:
    """Flatten to plain text, for text email and PagerDuty details."""
    out: list[str] = []
    for block in blocks or []:
        if block.get("kind") == PROSE:
            out.append(block.get("text", ""))
        elif block.get("kind") == SNIPPET:
            if block.get("caption"):
                out.append(f"{block['caption']}:")
            out.append("\n".join(f"    {line}" for line in block.get("code", "").splitlines()))
            if block.get("caution"):
                out.append(f"    ! {block['caution']}")
    return "\n\n".join(part for part in out if part)


def render_code_only(blocks: list[dict[str, str]] | None) -> str:
    """Just the runnable parts, concatenated. Powers "copy all"."""
    return "\n\n".join(b.get("code", "") for b in snippets(blocks))


def is_valid(blocks: object) -> bool:
    """Whether a stored value is a well-formed block list."""
    if not isinstance(blocks, list):
        return False
    for block in blocks:
        if not isinstance(block, dict):
            return False
        kind = block.get("kind")
        if kind == PROSE:
            if not isinstance(block.get("text"), str):
                return False
        elif kind == SNIPPET:
            if not isinstance(block.get("code"), str):
                return False
            if block.get("language") not in {"sql", "shell"}:
                return False
        else:
            return False
    return True


__all__ = [
    "PROSE",
    "SNIPPET",
    "is_valid",
    "prose",
    "quote_ident",
    "quote_literal",
    "render_code_only",
    "render_text",
    "shell",
    "snippets",
    "sql",
]
