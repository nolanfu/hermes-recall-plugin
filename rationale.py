"""Optional ``<rationale>`` block (step 5).

A SOUL line asks the model to end replies with ``<rationale>…</rationale>``. The
``transform_llm_output`` hook strips it before the reply is stored or sent and stashes it for
the turn; the ``post_llm_call`` recorder picks it up. Works on every provider, unlike native
reasoning. The rationale is written after the fact, so it's stored next to native reasoning
(``rationale`` column), never in place of it."""

from __future__ import annotations

import re
import threading
from typing import Any, Optional

RATIONALE_CAP = 2000
SILENT_MARKER = "[SILENT]"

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


class RationaleStash:
    """Rationale per ``(session_id, turn_id)``, from the transform hook to the recorder."""

    MAX = 256

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], str] = {}
        self._lock = threading.Lock()

    def put(self, session_id: Any, turn_id: Any, rationale: str) -> None:
        with self._lock:
            if len(self._items) >= self.MAX:
                self._items.pop(next(iter(self._items)))
            self._items[(str(session_id or ""), str(turn_id or ""))] = rationale

    def pop(self, session_id: Any, turn_id: Any) -> Optional[str]:
        with self._lock:
            return self._items.pop((str(session_id or ""), str(turn_id or "")), None)


def make_transform(stash: RationaleStash):
    def on_transform_llm_output(response_text: Any = None, session_id: str = "", turn_id: Any = None,
                                **kwargs: Any) -> Optional[str]:
        if not isinstance(response_text, str) or "<rationale" not in response_text.lower():
            return None
        cleaned, rationale = split_rationale(response_text)
        if rationale:
            stash.put(session_id, turn_id, rationale)
        # Hermes ignores an empty rewrite, which would leak the block: a reply that was only a
        # rationale means the model chose not to answer.
        return cleaned or SILENT_MARKER
    return on_transform_llm_output
