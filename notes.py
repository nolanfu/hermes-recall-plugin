"""Private notes: ``<note>…</note>`` blocks the agent writes to its future self.

The ``transform_llm_output`` hook strips notes (and the optional ``<rationale>``) from the reply
before Hermes stores or sends it, and stashes them for the turn. The ``post_llm_call`` recorder
saves them with the turn, keyed by ``reply_hash``: a hash of the reply exactly as Hermes persists
it. On every later request, the ``llm_request`` middleware (``reinsert.py``) finds that assistant
message in the outgoing history by the same hash and appends the notes to it.

Pure functions, no Hermes imports."""

from __future__ import annotations

import datetime as _dt
import hashlib
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Optional

from .rationale import split_rationale

NOTE_CHAR_CAP = 1000
NOTES_PER_REPLY = 3
SILENT_MARKER = "[SILENT]"

CUT_MARKER = " …[note cut: notes are capped at {cap} characters]"
DROPPED_MARKER = "\n…[{n} more note(s) dropped: at most {cap} notes per reply]"

# ``<note>…</note>``, plus ``<private_note …>…</private_note>`` in case the model copies the
# form it sees in its history. Unclosed tags are left alone (see split_notes).
_NOTE_RE = re.compile(
    r"(?P<pre>[ \t]*)<(?P<tag>note|private_note)\b[^>]*>(?P<body>.*?)</(?P=tag)\s*>(?P<post>[ \t]*)",
    re.S | re.I)
_BLANK_RUN_RE = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")
_PUNCT = set(".,;:!?)]}")


def _replace(m: re.Match) -> str:
    """Join the text around a removed note: keep one space between words, none before
    punctuation, and don't leave trailing spaces on a line."""
    if not (m.group("pre") or m.group("post")):
        return ""
    after = m.string[m.end():m.end() + 1]
    before = m.string[m.start() - 1:m.start()] if m.start() else ""
    if after in ("", "\n") or after in _PUNCT or before in ("", "\n"):
        return ""
    return " "


def cap_notes(notes: list[str]) -> list[str]:
    """Apply the per-note and per-reply caps, with visible markers so the model learns them."""
    out = []
    for note in notes[:NOTES_PER_REPLY]:
        if len(note) > NOTE_CHAR_CAP:
            note = note[:NOTE_CHAR_CAP].rstrip() + CUT_MARKER.format(cap=NOTE_CHAR_CAP)
        out.append(note)
    extra = len(notes) - NOTES_PER_REPLY
    if extra > 0 and out:
        out[-1] += DROPPED_MARKER.format(n=extra, cap=NOTES_PER_REPLY)
    return out


def split_notes(text: str) -> tuple[str, list[str]]:
    """Return ``(text without note blocks, notes in order, capped)``. Text without a closed
    ``<note>`` block comes back unchanged, so a reply that merely mentions the tag isn't mangled."""
    if "<" not in text:
        return text, []
    found = [m.group("body").strip() for m in _NOTE_RE.finditer(text)]
    if not found:
        return text, []
    cleaned = _NOTE_RE.sub(_replace, text)
    cleaned = _BLANK_RUN_RE.sub("\n\n", cleaned).strip()
    return cleaned, cap_notes([n for n in found if n])


def reply_hash(text: Any) -> Optional[str]:
    """Hash of a reply as it appears in history. Whitespace runs are collapsed so the hash
    survives the small re-wrapping providers and adapters do; None for an empty reply."""
    if not isinstance(text, str):
        return None
    norm = " ".join(text.split())
    if not norm:
        return None
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def render_notes(notes: list[tuple[str, float]]) -> str:
    """The text appended to an assistant message: one ``<private_note>`` element per note.
    Deterministic (same notes, same bytes) so the prompt cache prefix stays stable."""
    parts = []
    for text, created_at in notes:
        when = _dt.datetime.fromtimestamp(float(created_at or 0), _dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
        body = re.sub(r"</?private_note", lambda m: m.group(0).replace("<", "&lt;"), text, flags=re.I)
        parts.append(f'<private_note written_at="{when} UTC">{body}</private_note>')
    return "\n".join(parts)


# -- stash: transform hook -> recorder ---------------------------------------------------------

@dataclass
class TurnOutput:
    rationale: Optional[str] = None
    notes: list[str] = field(default_factory=list)


class OutputStash:
    """What the transform pulled out of a reply, per ``(session_id, turn_id)``, until the
    recorder picks it up in ``post_llm_call``."""

    MAX = 256

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], TurnOutput] = {}
        self._lock = threading.Lock()

    def put(self, session_id: Any, turn_id: Any, output: TurnOutput) -> None:
        with self._lock:
            if len(self._items) >= self.MAX:
                self._items.pop(next(iter(self._items)))
            self._items[(str(session_id or ""), str(turn_id or ""))] = output

    def pop(self, session_id: Any, turn_id: Any) -> Optional[TurnOutput]:
        with self._lock:
            return self._items.pop((str(session_id or ""), str(turn_id or "")), None)


def make_transform(stash: OutputStash):
    """One ``transform_llm_output`` callback for both ``<rationale>`` and ``<note>`` blocks
    (Hermes uses the first hook that returns a rewrite, so they can't be separate hooks)."""

    def on_transform_llm_output(response_text: Any = None, session_id: str = "", turn_id: Any = None,
                                **kwargs: Any) -> Optional[str]:
        if not isinstance(response_text, str):
            return None
        lowered = response_text.lower()
        if "<rationale" not in lowered and "note" not in lowered:
            return None
        cleaned, notes = split_notes(response_text)
        cleaned, rationale = split_rationale(cleaned)
        if not notes and rationale is None and cleaned == response_text:
            return None
        if notes or rationale:
            stash.put(session_id, turn_id, TurnOutput(rationale=rationale, notes=notes))
        # Hermes ignores an empty rewrite, which would leak the blocks: a reply that was only
        # notes or a rationale means the model chose not to answer.
        return cleaned or SILENT_MARKER

    return on_transform_llm_output
