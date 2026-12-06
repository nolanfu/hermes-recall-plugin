"""``gateway_platform_event`` ``final_delivered`` listener: link sent message IDs to the turn.

The event comes from the fork's core patch (``gateway/final_delivery_event.py``)."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Iterable, Optional

from .store import Store

logger = logging.getLogger(__name__)

# A final is sent right after its turn ends; anything older is not this send's turn.
MATCH_WINDOW_S = 30 * 60


class Linker:
    def __init__(self, *, store_getter: Callable[[], Store],
                 platforms: Callable[[], Iterable[str]],
                 clock: Callable[[], float] = time.time) -> None:
        self._store_getter = store_getter
        self._platforms = platforms
        self._clock = clock

    def on_platform_event(self, platform: str = "", event_type: str = "", payload: Optional[dict] = None,
                          **kwargs: Any) -> None:
        if event_type != "final_delivered":
            return
        try:
            self._link(str(platform or "").lower(), payload or {})
        except Exception:
            logger.warning("reasoning_recall: failed to link delivered final", exc_info=True)

    def _find_turn(self, store: Store, platform: str, chat_id: str, session_key: Optional[str],
                   inbound: Optional[str]) -> Optional[str]:
        since = self._clock() - MATCH_WINDOW_S
        with store.lock:
            if inbound:
                row = store.conn.execute(
                    "SELECT turn_id FROM turns WHERE platform = ? AND chat_id = ? AND inbound_msg_id = ? "
                    "AND status = 'pending' AND created_at >= ? ORDER BY created_at DESC LIMIT 1",
                    (platform, chat_id, inbound, since)).fetchone()
                if row:
                    return row[0]
            # Batched/queued inbound ids can differ from the turn's own: newest pending turn here.
            row = store.conn.execute(
                "SELECT turn_id FROM turns WHERE platform = ? AND chat_id = ? "
                "AND (? IS NULL OR session_key = ?) AND status = 'pending' AND created_at >= ? "
                "ORDER BY created_at DESC LIMIT 1",
                (platform, chat_id, session_key, session_key, since)).fetchone()
            return row[0] if row else None

    def _link(self, platform: str, payload: dict) -> Optional[str]:
        if platform not in {str(p).lower() for p in (self._platforms() or ())}:
            return None
        if not payload.get("success", True):
            return None
        chat_id = str(payload.get("chat_id") or "")
        ids = [str(i) for i in (payload.get("message_ids") or []) if i is not None and str(i)]
        if not chat_id or not ids:
            return None
        inbound = payload.get("inbound_message_id")
        store = self._store_getter()
        turn_id = self._find_turn(store, platform, chat_id, payload.get("session_key") or None,
                                  str(inbound) if inbound else None)
        if turn_id is None:
            logger.debug("reasoning_recall: no pending turn for delivered final in %s", chat_id)
            return None
        with store.lock:
            store.conn.executemany(
                "INSERT OR REPLACE INTO sent_messages (platform, chat_id, message_id, turn_id, part) "
                "VALUES (?, ?, ?, ?, ?)", [(platform, chat_id, mid, turn_id, i) for i, mid in enumerate(ids)])
            store.conn.execute("UPDATE turns SET status = 'delivered' WHERE turn_id = ?", (turn_id,))
            store.conn.commit()
        return turn_id
