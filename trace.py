"""Build a turn's reasoning trace from ``post_llm_call``'s ``conversation_history``.

Pure functions, no Hermes imports, so they can be unit tested without a Hermes install.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

ARGS_CAP = 300
TOOL_RESULT_CAP = 200
INBOUND_CAP = 2000

_THINK_RE = re.compile(r"<(think|thinking|reasoning)>(.*?)</\1>", re.S | re.I)

# Models whose providers return summarized (not raw) reasoning.
_SUMMARY_MODEL_RE = re.compile(r"(claude|anthropic|(^|[/:])gpt-|(^|[/:])o[1-9]\b|codex)", re.I)

# Mirrors gateway.response_filters.LIVE_GATEWAY_SILENT_MARKERS (v0.23.6); only used when the
# Hermes helper can't be imported (unit tests).
_FALLBACK_SILENT_MARKERS = frozenset({"[SILENT]", "SILENT", "NO_REPLY", "NO REPLY"})


@dataclass
class TurnTrace:
    steps: list[dict] = field(default_factory=list)
    final_text: str = ""
    final_uid: Optional[str] = None
    reasoning_kind: str = "none"  # full | summary | none
    inbound_text: str = ""


def _text(value: Any) -> str:
    """Flatten message content (str or a list of content parts) to plain text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for part in value:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        return value["text"]
    return str(value)


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _reasoning_details_text(details: Any) -> tuple[str, bool]:
    """Readable text from ``reasoning_details`` entries, and whether any entry was a summary.
    Encrypted entries carry no readable text and are skipped."""
    texts, saw_summary = [], False
    if not isinstance(details, list):
        return "", False
    for d in details:
        if not isinstance(d, dict):
            continue
        kind = str(d.get("type") or "")
        if "encrypted" in kind:
            continue
        if "summary" in kind:
            saw_summary = True
        for key in ("text", "summary", "thinking"):
            val = d.get(key)
            if isinstance(val, str) and val.strip():
                texts.append(val.strip())
                break
            if isinstance(val, list):  # OpenAI-style summary: [{"type": "summary_text", "text": ...}]
                joined = "\n".join(_text(v) for v in val).strip()
                if joined:
                    texts.append(joined)
                    break
    return "\n\n".join(texts), saw_summary


def step_reasoning(msg: dict) -> tuple[str, bool]:
    """Reasoning text for one assistant message, and whether it came from a summarizing carrier."""
    reasoning = msg.get("reasoning")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning.strip(), False
    rc = msg.get("reasoning_content")
    if isinstance(rc, str) and rc.strip():
        return rc.strip(), False
    text, saw_summary = _reasoning_details_text(msg.get("reasoning_details"))
    if text:
        return text, saw_summary
    # Inline <think> blocks (Hermes normally strips these at the storage boundary).
    content = _text(msg.get("content"))
    inline = [m.group(2).strip() for m in _THINK_RE.finditer(content)]
    inline = [t for t in inline if t]
    if inline:
        return "\n\n".join(inline), False
    return "", False


def _strip_think(text: str) -> str:
    return _THINK_RE.sub("", text).strip()


def _tool_call_entry(tc: Any) -> dict:
    fn = tc.get("function") if isinstance(tc, dict) else None
    fn = fn if isinstance(fn, dict) else {}
    name = fn.get("name") or (tc.get("name") if isinstance(tc, dict) else None) or "?"
    args = fn.get("arguments", tc.get("arguments") if isinstance(tc, dict) else None)
    if not isinstance(args, str):
        try:
            args = json.dumps(args, ensure_ascii=False)
        except (TypeError, ValueError):
            args = str(args)
    return {"name": str(name), "args": _cap(args or "", ARGS_CAP),
            "id": tc.get("id") if isinstance(tc, dict) else None}


def find_turn_start(history: list, user_message: Any = None) -> int:
    """Index of the user row that opened this turn (-1 if none).

    Walks back to the last ``role: user`` row, the same boundary Hermes's
    ``_last_turn_reasoning()`` uses. When ``user_message`` is known and an earlier user row
    holds it while later user rows don't (e.g. a mid-turn nudge), that earlier row wins."""
    last_user = -1
    for i in range(len(history) - 1, -1, -1):
        m = history[i]
        if isinstance(m, dict) and m.get("role") == "user":
            last_user = i
            break
    if last_user < 0:
        return -1
    wanted = _text(user_message).strip() if user_message is not None else ""
    if not wanted:
        return last_user
    if wanted in _text(history[last_user].get("content")):
        return last_user
    # Look a few user rows further back for the row that actually carries the user's text.
    seen = 0
    for i in range(last_user - 1, -1, -1):
        m = history[i]
        if not (isinstance(m, dict) and m.get("role") == "user"):
            continue
        seen += 1
        if wanted in _text(m.get("content")):
            return i
        if seen >= 3:
            break
    return last_user


def is_summary_model(model: Any) -> bool:
    return bool(model) and bool(_SUMMARY_MODEL_RE.search(str(model)))


def build_trace(history: list, *, user_message: Any = None, assistant_response: Any = None,
                model: Any = None, redact: Optional[Callable[[str], str]] = None) -> TurnTrace:
    """Snapshot the current turn's assistant steps in order.

    Each step: ``{"reasoning", "tool_calls": [{"name", "args", "result_preview"}], "text"}``.
    Reasoning on tool-call steps is kept because in tool-using turns the deciding thought is
    usually there, not on the final step (whose ``reasoning`` is often empty)."""
    redact = redact or (lambda s: s)
    history = list(history or [])
    start = find_turn_start(history, user_message)
    turn = history[start + 1:] if start >= 0 else history

    trace = TurnTrace()
    if start >= 0:
        inbound = _text(user_message) if user_message else _text(history[start].get("content"))
        trace.inbound_text = _cap(redact(inbound.strip()), INBOUND_CAP)

    pending_calls: dict[str, dict] = {}
    any_reasoning = summary_carrier = False
    last_assistant: Optional[dict] = None

    for msg in turn:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "assistant":
            last_assistant = msg
            reasoning, from_summary = step_reasoning(msg)
            if reasoning:
                any_reasoning = True
                summary_carrier = summary_carrier or from_summary
            if msg.get("anthropic_content_blocks") or msg.get("codex_reasoning_items"):
                summary_carrier = True
            calls = []
            for tc in msg.get("tool_calls") or []:
                entry = _tool_call_entry(tc)
                entry["args"] = redact(entry["args"])
                entry["result_preview"] = None
                if entry.get("id"):
                    pending_calls[str(entry["id"])] = entry
                calls.append(entry)
            step = {"reasoning": reasoning, "tool_calls": calls,
                    "text": _strip_think(_text(msg.get("content")))}
            trace.steps.append(step)
        elif role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            target = pending_calls.get(call_id)
            if target is None:
                # Unmatched result: attach to the first call of the latest step still missing one.
                for step in reversed(trace.steps):
                    target = next((c for c in step["tool_calls"] if c["result_preview"] is None), None)
                    if target is not None or step["tool_calls"]:
                        break
            if target is not None and target.get("result_preview") is None:
                target["result_preview"] = _cap(redact(_text(msg.get("content")).strip()), TOOL_RESULT_CAP)

    for step in trace.steps:
        for c in step["tool_calls"]:
            c.pop("id", None)

    final = _text(assistant_response) if assistant_response is not None else ""
    if not final and last_assistant is not None:
        final = _strip_think(_text(last_assistant.get("content")))
    trace.final_text = final
    if last_assistant is not None:
        uid = last_assistant.get("message_uid")
        trace.final_uid = uid if isinstance(uid, str) and uid else None

    if any_reasoning:
        trace.reasoning_kind = "summary" if (summary_carrier or is_summary_model(model)) else "full"
    return trace


# Zero-width and other invisible characters a model may send instead of the silence marker.
_INVISIBLE_RE = re.compile(r"[\s\u200b\u200c\u200d\u2060\ufeff\u00ad]+")


def is_silence(response: Any) -> bool:
    """True when the agent chose not to answer: the final reply is exactly a silence marker, or
    it is non-empty but holds only invisible characters (Claude sometimes sends a lone
    zero-width space instead of ``[SILENT]``; Hermes delivers that as an invisible message)."""
    if isinstance(response, str) and response and not _INVISIBLE_RE.sub("", response):
        return True
    try:
        from gateway.response_filters import is_intentional_silence_response
        return bool(is_intentional_silence_response(response))
    except Exception:
        return isinstance(response, str) and response.strip().upper() in _FALLBACK_SILENT_MARKERS
