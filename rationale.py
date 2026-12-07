"""Optional ``<rationale>`` block (step 5).

A SOUL line asks the model to end replies with ``<rationale>…</rationale>``. The
``transform_llm_output`` hook (``notes.make_transform``, shared with private notes) strips it
before the reply is stored or sent and stashes it for the turn; the ``post_llm_call`` recorder
picks it up. Works on every provider, unlike native
reasoning. The rationale is written after the fact, so it's stored next to native reasoning
(``rationale`` column), never in place of it."""

from __future__ import annotations

import re
from typing import Optional

RATIONALE_CAP = 2000

_BLOCK_RE = re.compile(r"<rationale>(.*?)</rationale>", re.S | re.I)
_UNCLOSED_RE = re.compile(r"<rationale>(.*)\Z", re.S | re.I)


def split_rationale(text: str) -> tuple[str, Optional[str]]:
    """Return ``(text without rationale blocks, rationale or None)``. An unclosed trailing
    ``<rationale>`` (output cut off) is stripped too, so it never reaches the chat."""
    parts = [m.group(1).strip() for m in _BLOCK_RE.finditer(text)]
    cleaned = _BLOCK_RE.sub("", text)
    m = _UNCLOSED_RE.search(cleaned)
    if m:
        parts.append(m.group(1).strip())
        cleaned = cleaned[: m.start()]
    parts = [p for p in parts if p]
    if not parts and cleaned == text:
        return text, None
    rationale = "\n\n".join(parts)
    return cleaned.strip(), (rationale[:RATIONALE_CAP] if rationale else None)
