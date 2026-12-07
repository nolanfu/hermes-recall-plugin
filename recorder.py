"""``post_llm_call`` handler: snapshot each turn's reasoning into the plugin store."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Callable, Iterable, Optional

from .notes import reply_hash
from .store import Store
from .trace import build_trace, is_silence

logger = logging.getLogger(__name__)

DEFAULT_PLATFORMS = ("telegram",)


def _hermes_session_env(name: str, default: str = "") -> str:
    from gateway.session_context import get_session_env
    return get_session_env(name, default)


class Recorder:
    def __init__(self, *, store_getter: Callable[[], Store],
                 session_env: Callable[[str, str], str] = _hermes_session_env,
                 platforms: Callable[[], Iterable[str]] = lambda: DEFAULT_PLATFORMS,
                 redact: Optional[Callable[[str], str]] = None,
                 output_stash: Any = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._store_getter = store_getter
        self._env = session_env
        self._platforms = platforms
        self._redact = redact
        self._output_stash = output_stash
        self._clock = clock

    def _env_value(self, *names: str) -> str:
        for name in names:
            try:
                value = self._env(name, "")
            except Exception:
                value = ""
            if value:
                return str(value)
        return ""

    def on_post_llm_call(self, session_id: str = "", user_message: Any = None,
                         assistant_response: Any = None, conversation_history: Optional[list] = None,
                         model: str = "", platform: str = "", turn_id: Any = None,
                         **kwargs: Any) -> None:
        """Hook callback. Never raises: a recording failure must not affect the turn."""
        try:
            self._record(session_id=session_id, user_message=user_message,
                         assistant_response=assistant_response,
                         conversation_history=conversation_history or [], model=model,
                         platform=platform, turn_id=turn_id)
        except Exception:
            logger.warning("reasoning_recall: failed to record turn", exc_info=True)

    def _record(self, *, session_id, user_message, assistant_response, conversation_history,
                model, platform, turn_id) -> Optional[str]:
        stashed = self._output_stash.pop(session_id, turn_id) if self._output_stash else None
        rationale = stashed.rationale if stashed else None
        notes = list(stashed.notes) if stashed else []
        platform = (platform or self._env_value("HERMES_SESSION_PLATFORM") or "").lower()
        allowed = {str(p).lower() for p in (self._platforms() or ())}
        if platform not in allowed:
            return None
        chat_id = self._env_value("HERMES_SESSION_CHAT_ID")
        if not chat_id:
            # Without a chat we can't scope lookups, so the row would never be recallable.
            logger.debug("reasoning_recall: no chat id in session context, skipping turn")
            return None

        trace = build_trace(conversation_history, user_message=user_message,
                            assistant_response=assistant_response, model=model,
                            redact=self._redact)
        silent = is_silence(assistant_response)
        final_text = trace.final_text
        if self._redact and final_text:
            final_text = self._redact(final_text)

        row = {
            "turn_id": uuid.uuid4().hex,
            "hermes_turn_id": str(turn_id) if turn_id is not None else None,
            "session_id": session_id or self._env_value("HERMES_SESSION_ID") or None,
            "session_key": self._env_value("HERMES_SESSION_KEY") or None,
            "platform": platform,
            "chat_id": chat_id,
            "thread_id": self._env_value("HERMES_SESSION_THREAD_ID") or None,
            "inbound_msg_id": self._env_value("HERMES_SESSION_MESSAGE_ID") or None,
            "inbound_text": trace.inbound_text or None,
            "actor_id": self._env_value("HERMES_SESSION_ACTOR_ID", "HERMES_SESSION_USER_ID") or None,
            "actor_name": self._env_value("HERMES_SESSION_ACTOR_NAME", "HERMES_SESSION_USER_NAME") or None,
            "model": model or None,
            "created_at": self._clock(),
            "final_text": final_text,
            "final_uid": trace.final_uid,
            "trace_json": trace.steps,
            "rationale": self._redact_text(rationale) if rationale else None,
            "reasoning_kind": trace.reasoning_kind,
            "status": "silent" if silent else "pending",
            # Hash of the reply exactly as Hermes persists it (after the transform, before
            # redaction), so reinsert.py can find this message in later requests.
            "reply_hash": reply_hash(assistant_response),
        }
        notes = [self._redact_text(n) for n in notes]
        note_rows = [{
            "turn_id": row["turn_id"], "idx": i, "session_id": row["session_id"],
            "session_key": row["session_key"], "platform": platform, "chat_id": chat_id,
            "thread_id": row["thread_id"], "text": text, "created_at": row["created_at"],
            "reply_hash": row["reply_hash"],
        } for i, text in enumerate(notes)]
        row["notes_text"] = "\n\n".join(notes) or None
        self._store_getter().insert_turn(row, note_rows)
        return row["turn_id"]

    def _redact_text(self, text: str) -> str:
        return self._redact(text) if self._redact else text
