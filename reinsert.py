"""``llm_request`` middleware: put private notes back next to the replies they belong to.

On every provider request, walk the outgoing history, hash each past assistant reply the same
way the recorder hashed it (``notes.reply_hash``), and append that turn's notes to the message as
``<private_note>`` text. The current turn (everything after the last real user message) is left
alone. The insertion is deterministic, so a past message renders to the same bytes on every
request and the prompt cache prefix stays stable.

Request shapes:
  anthropic_messages  ``messages``: content is a string or a list of content blocks
  chat_completions    ``messages``: content is a string or a list of parts
  codex_responses     ``input``: role items whose content is a string or ``output_text`` parts
Anything else passes through untouched.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Iterable, Optional

from .notes import render_notes, reply_hash
from .recorder import DEFAULT_PLATFORMS, _hermes_session_env
from .store import Store

logger = logging.getLogger(__name__)

_TOOL_BLOCK_TYPES = {"tool_use", "server_tool_use", "function_call"}


# -- per-shape helpers -------------------------------------------------------------------------

def _block_text(content: Any, text_types: set[str]) -> Optional[str]:
    """Visible text of a message's content; None when the content isn't text we understand."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    texts = []
    for block in content:
        if isinstance(block, str):
            texts.append(block)
        elif isinstance(block, dict):
            if block.get("type") in _TOOL_BLOCK_TYPES:
                return None  # a tool-call step, never a turn's final reply
            if block.get("type") in text_types and isinstance(block.get("text"), str):
                texts.append(block["text"])
    return "\n".join(texts)


def _is_real_user(msg: dict, tool_result_types: set[str]) -> bool:
    """A user message that starts a turn, as opposed to one that only carries tool results."""
    if msg.get("role") != "user":
        return False
    content = msg.get("content")
    if isinstance(content, list) and content:
        return any(not (isinstance(b, dict) and b.get("type") in tool_result_types) for b in content)
    return True


class _Shape:
    """Where the history lives in a request and how to read and extend an assistant message."""

    def __init__(self, key: str, text_types: set[str], note_type: str,
                 tool_result_types: set[str], item_filter: Callable[[dict], bool] = lambda m: True,
                 string_join: str = "\n\n") -> None:
        self.key = key
        self.text_types = text_types
        self.note_type = note_type
        self.tool_result_types = tool_result_types
        self.item_filter = item_filter
        self.string_join = string_join

    def messages(self, request: dict) -> Optional[list]:
        msgs = request.get(self.key)
        return msgs if isinstance(msgs, list) else None

    def past_assistant(self, msgs: list) -> list[tuple[int, str]]:
        """``(index, text)`` of each assistant message before the current turn."""
        last_user = None
        for i in range(len(msgs) - 1, -1, -1):
            m = msgs[i]
            if isinstance(m, dict) and self.item_filter(m) and _is_real_user(m, self.tool_result_types):
                last_user = i
                break
        if last_user is None:
            return []
        out = []
        for i in range(last_user):
            m = msgs[i]
            if not (isinstance(m, dict) and m.get("role") == "assistant" and self.item_filter(m)):
                continue
            if m.get("tool_calls"):
                continue
            text = _block_text(m.get("content"), self.text_types)
            if text is not None:
                out.append((i, text))
        return out

    def append(self, msg: dict, rendered: str) -> dict:
        msg = dict(msg)
        content = msg.get("content")
        if isinstance(content, str):
            if self.note_type == "text_block_always":
                msg["content"] = [{"type": "text", "text": content}, {"type": "text", "text": rendered}]
            else:
                msg["content"] = (content + self.string_join + rendered) if content else rendered
            return msg
        blocks = [dict(b) if isinstance(b, dict) else b for b in (content or [])]
        block_type = "text" if self.note_type == "text_block_always" else self.note_type
        note = {"type": block_type, "text": rendered}
        # Keep the cache breakpoint at the end of the message, so it covers the note too.
        if blocks and isinstance(blocks[-1], dict) and "cache_control" in blocks[-1]:
            note["cache_control"] = blocks[-1].pop("cache_control")
        blocks.append(note)
        msg["content"] = blocks
        return msg


SHAPES = {
    # Anthropic: a string assistant content becomes [text, note] blocks; cache_control moves to
    # the note block.
    "anthropic_messages": _Shape("messages", {"text"}, "text_block_always", {"tool_result"}),
    "chat_completions": _Shape("messages", {"text"}, "text", set()),
    "codex_responses": _Shape(
        "input", {"output_text", "text"}, "output_text", set(),
        item_filter=lambda m: m.get("type") in (None, "message")),
}


def detect_shape(request: dict, api_mode: str = "") -> Optional[_Shape]:
    if api_mode in SHAPES:
        shape = SHAPES[api_mode]
        return shape if shape.messages(request) is not None else None
    if api_mode:
        return None
    # No api_mode (tests, older callers): Responses requests carry ``input``; Anthropic ones a
    # top-level ``system``; everything else with ``messages`` is treated as Chat Completions.
    if isinstance(request.get("input"), list):
        return SHAPES["codex_responses"]
    if isinstance(request.get("messages"), list):
        return SHAPES["anthropic_messages"] if "system" in request else SHAPES["chat_completions"]
    return None


# -- matching ----------------------------------------------------------------------------------

def match_turns(occurrences: list[tuple[int, str]], stored: list[dict]) -> dict[int, str]:
    """Map message index -> turn_id. Occurrences and stored turns are grouped by hash and
    aligned from the newest end: compaction and ``/new`` drop the oldest messages from history,
    never the newest, so the k-th newest "ok" in the request is the k-th newest stored "ok"."""
    by_hash_req: dict[str, list[int]] = {}
    for idx, h in occurrences:
        by_hash_req.setdefault(h, []).append(idx)
    by_hash_db: dict[str, list[str]] = {}
    for row in stored:
        by_hash_db.setdefault(row["reply_hash"], []).append(row["turn_id"])
    out: dict[int, str] = {}
    for h, idxs in by_hash_req.items():
        turns = by_hash_db.get(h) or []
        for idx, turn_id in zip(reversed(idxs), reversed(turns)):
            out[idx] = turn_id
    return out


class Reinserter:
    def __init__(self, *, store_getter: Callable[[], Store],
                 session_env: Callable[[str, str], str] = _hermes_session_env,
                 platforms: Callable[[], Iterable[str]] = lambda: DEFAULT_PLATFORMS) -> None:
        self._store_getter = store_getter
        self._env = session_env
        self._platforms = platforms

    def _env_value(self, name: str) -> str:
        try:
            return str(self._env(name, "") or "")
        except Exception:
            return ""

    def on_llm_request(self, request: Any = None, api_mode: str = "", platform: str = "",
                       **kwargs: Any) -> Optional[dict]:
        """Middleware callback. Never raises; returns ``{"request": ...}`` only when notes were added."""
        try:
            new = self._apply(request, api_mode=api_mode or "", platform=platform or "")
        except Exception:
            logger.warning("reasoning_recall: note reinsertion failed, request sent unchanged",
                           exc_info=True)
            return None
        if new is None:
            return None
        return {"request": new, "source": "reasoning_recall", "reason": "private notes"}

    def _apply(self, request: Any, *, api_mode: str, platform: str) -> Optional[dict]:
        if not isinstance(request, dict):
            return None
        platform = (platform or self._env_value("HERMES_SESSION_PLATFORM")).lower()
        if platform not in {str(p).lower() for p in (self._platforms() or ())}:
            return None
        chat_id = self._env_value("HERMES_SESSION_CHAT_ID")
        if not chat_id:
            return None
        shape = detect_shape(request, api_mode)
        if shape is None:
            return None
        msgs = shape.messages(request)
        past = shape.past_assistant(msgs)
        occurrences = [(i, h) for i, text in past if (h := reply_hash(text))]
        if not occurrences:
            return None

        stored = self.stored_turns(platform, chat_id, self._env_value("HERMES_SESSION_KEY"),
                                   {h for _, h in occurrences})
        if not stored:
            return None
        mapping = match_turns(occurrences, stored)
        notes = self._store_getter().notes_for_turns(sorted(set(mapping.values())))
        if not notes:
            return None

        new_msgs = list(msgs)
        changed = False
        for idx, turn_id in sorted(mapping.items()):
            rows = notes.get(turn_id)
            if not rows:
                continue
            rendered = render_notes([(r["text"], r["created_at"]) for r in rows])
            new_msgs[idx] = shape.append(msgs[idx], rendered)
            changed = True
        if not changed:
            return None
        out = dict(request)
        out[shape.key] = new_msgs
        return out

    def stored_turns(self, platform: str, chat_id: str, session_key: str,
                     hashes: set[str]) -> list[dict]:
        """Recorded turns in this conversation whose reply hash appears in the request, oldest
        first. Scoped to the session key when there is one (it separates people in a group with
        ``group_sessions_per_user``), else to the chat."""
        store = self._store_getter()
        hashes_l = sorted(hashes)
        marks = ", ".join("?" for _ in hashes_l)
        if session_key:
            where, params = "session_key = ?", [session_key]
        else:
            where, params = "platform = ? AND chat_id = ?", [platform, chat_id]
        with store.lock:
            cur = store.conn.execute(
                f"SELECT turn_id, reply_hash FROM turns WHERE {where} AND reply_hash IN ({marks}) "
                "ORDER BY created_at, rowid", params + hashes_l)
            return [{"turn_id": r[0], "reply_hash": r[1]} for r in cur.fetchall()]
