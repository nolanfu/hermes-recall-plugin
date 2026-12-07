"""``pre_gateway_dispatch``: when a message replies to one of the agent's own replies (or to a
message the agent chose not to answer), add a one-line hint naming the ``recall_reasoning`` call.

It's only a hint: nothing is loaded into context unless the agent calls the tool. Slash commands
are left alone, except ``/why`` sent as a reply, which becomes ``/why <replied-to message ID>``."""

from __future__ import annotations

import logging
from typing import Any, Callable, Iterable, Optional

from .store import Store
from .why import is_why_command, why_args

logger = logging.getLogger(__name__)


def _value(x: Any) -> str:
    return str(getattr(x, "value", x) or "")


class Hinter:
    def __init__(self, *, store_getter: Callable[[], Store],
                 platforms: Callable[[], Iterable[str]]) -> None:
        self._store_getter = store_getter
        self._platforms = platforms

    def on_pre_gateway_dispatch(self, event: Any = None, **kwargs: Any) -> Optional[dict]:
        try:
            return self._hint(event)
        except Exception:
            logger.warning("reasoning_recall: reply-to hint failed", exc_info=True)
            return None

    def hint_line(self, platform: str, chat_id: str, reply_to: str) -> Optional[str]:
        store = self._store_getter()
        with store.lock:
            sent = store.conn.execute(
                "SELECT 1 FROM sent_messages WHERE platform = ? AND chat_id = ? AND message_id = ?",
                (platform, chat_id, reply_to)).fetchone()
            if sent:
                return (f'[This replies to your message #{reply_to}. '
                        f'recall_reasoning(message_id="{reply_to}") shows why you sent it.]')
            silent = store.conn.execute(
                "SELECT 1 FROM turns WHERE platform = ? AND chat_id = ? AND inbound_msg_id = ? "
                "AND status = 'silent'", (platform, chat_id, reply_to)).fetchone()
            if silent:
                return (f'[This replies to message #{reply_to}, which you chose not to answer. '
                        f'recall_reasoning(message_id="{reply_to}") shows why.]')
        return None

    def _hint(self, event: Any) -> Optional[dict]:
        if event is None or getattr(event, "internal", False):
            return None
        reply_to = getattr(event, "reply_to_message_id", None)
        source = getattr(event, "source", None)
        if not reply_to or source is None:
            return None
        platform = _value(getattr(source, "platform", "")).lower()
        if platform not in {str(p).lower() for p in (self._platforms() or ())}:
            return None
        chat_id = str(getattr(source, "chat_id", "") or "")
        text = getattr(event, "text", None)
        if not chat_id or not isinstance(text, str):
            return None
        if is_why_command(text):
            # `/why` sent as a reply: point it at the replied-to message.
            if why_args(text):
                return None
            return {"action": "rewrite", "text": f"/why {reply_to}"}
        if text.lstrip().startswith("/"):
            return None  # other slash commands: an appended hint would become their arguments
        line = self.hint_line(platform, chat_id, str(reply_to))
        if not line or line in text:
            return None
        return {"action": "rewrite", "text": f"{text}\n\n{line}"}
