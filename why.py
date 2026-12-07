"""``/why``: show the notes the agent recorded for one of its replies, straight from the database.

No model call: the handler reads the plugin DB and the gateway sends the text back as the
command's reply. That makes it the way for a person to read the record, where asking the agent
"why did you say that?" would send the record back through the model.

    /why               the agent's latest turn in this chat
    /why 5002          the turn behind message 5002 (one of its replies, or a message it skipped)
    /why deploy friday the latest turn whose reply, notes or rationale match these words
    (reply to a bot message with /why: that message; ``hinter.py`` fills in its ID)

Who may run it follows Hermes's own slash-command gate (``allow_admin_from`` /
``user_allowed_commands`` in the platform's ``extra:`` block). With no gate set, anyone the bot
answers can run it, and it posts in the chat where it was typed, so private notes become visible
to that chat.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import re
from typing import Any, Callable, Optional

from .recall import Recall
from .store import Store

logger = logging.getLogger(__name__)

DESCRIPTION = "Show the notes the bot recorded for one of its replies (no model call)"
ARGS_HINT = "[message id or words]"

TELEGRAM_LIMIT = 4096
QUOTE_CAP = 200
THINKING_CAP = 1000

_COMMAND_RE = re.compile(r"^/why(?:@\w+)?(?=\s|$)", re.IGNORECASE)


def is_why_command(text: str) -> bool:
    return bool(_COMMAND_RE.match((text or "").lstrip()))


def why_args(text: str) -> str:
    """Arguments of a ``/why`` message (``/why@botname 12`` → ``12``)."""
    return _COMMAND_RE.sub("", (text or "").lstrip(), count=1).strip()


def _value(x: Any) -> str:
    return str(getattr(x, "value", x) or "")


def _short(text: Optional[str], n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _when(ts: Any) -> str:
    return _dt.datetime.fromtimestamp(float(ts or 0), _dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _thinking(row: dict) -> str:
    try:
        steps = json.loads(row.get("trace_json") or "[]")
    except ValueError:
        return ""
    return "\n\n".join(s.get("reasoning") or "" for s in steps if isinstance(s, dict) and s.get("reasoning"))


class WhyCommand:
    def __init__(self, *, store_getter: Callable[[], Store]) -> None:
        self._store_getter = store_getter
        self._recall = Recall(store_getter=store_getter)

    def handle(self, raw_args: str = "", source: Any = None, **kwargs: Any) -> str:
        try:
            return self._handle(raw_args or "", source)
        except Exception:
            logger.warning("reasoning_recall: /why failed", exc_info=True)
            return "Couldn't read the notes database. The gateway log has the error."

    def find(self, store: Store, platform: str, chat_id: str, arg: str) -> tuple[str, Optional[dict]]:
        if arg.isdigit():
            rows = self._recall.by_message_id(store, platform, chat_id, arg)
            return f"message {arg}", (rows[0] if rows else None)
        if arg:
            rows = self._recall.search(store, platform, chat_id, arg, include_silent=True)
            if rows:
                rows.sort(key=lambda r: r.get("created_at") or 0, reverse=True)
            return f'"{_short(arg, 60)}"', (rows[0] if rows else None)
        rows = self._recall.last_n(store, platform, chat_id, 1, include_silent=True)
        return "the latest turn", (rows[0] if rows else None)

    def _handle(self, raw_args: str, source: Any) -> str:
        platform = _value(getattr(source, "platform", "")).lower()
        chat_id = str(getattr(source, "chat_id", "") or "")
        if not platform or not chat_id:
            return "/why only works inside a chat."
        arg = why_args(raw_args) if is_why_command(raw_args) else raw_args.strip()
        store = self._store_getter()
        label, row = self.find(store, platform, chat_id, arg)
        if row is None:
            return f"Nothing recorded for {label} in this chat."
        return self.render(store, row)

    def render(self, store: Store, row: dict) -> str:
        silent = row.get("status") == "silent"
        lines = [("Stayed silent" if silent else "Reply") + f" at {_when(row.get('created_at'))}"]
        if row.get("inbound_text"):
            who = row.get("actor_name") or "?"
            lines.append(f"Answering {who}: {_short(row['inbound_text'], QUOTE_CAP)}")
        if not silent:
            lines.append(f"Reply: {_short(row.get('final_text'), QUOTE_CAP)}")

        notes = [n["text"] for n in (store.notes_for_turns([row["turn_id"]]).get(row["turn_id"]) or [])]
        if not notes and row.get("notes_text"):
            notes = [row["notes_text"]]
        lines.append("")
        if notes:
            lines.append("Notes:")
            lines.extend(f"• {n.strip()}" for n in notes)
        else:
            lines.append("No notes on this turn.")
        if row.get("rationale"):
            lines += ["", f"Rationale: {row['rationale'].strip()}"]
        thinking = _thinking(row)
        if thinking:
            kind = "summary" if row.get("reasoning_kind") == "summary" else "trace"
            lines += ["", f"Thinking ({kind}): {_short(thinking, THINKING_CAP)}"]

        text = "\n".join(lines)
        return text if len(text) <= TELEGRAM_LIMIT else text[: TELEGRAM_LIMIT - 1] + "…"
