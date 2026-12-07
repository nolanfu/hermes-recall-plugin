from types import SimpleNamespace

import fixtures as fx
from reasoning_recall.hinter import Hinter
from reasoning_recall.linker import Linker
from reasoning_recall.recorder import Recorder


def ev(reply_to, text="@bot why did you say that?", chat="-100123", platform="telegram", internal=False):
    src = SimpleNamespace(platform=SimpleNamespace(value=platform), chat_id=chat)
    return SimpleNamespace(source=src, text=text, reply_to_message_id=reply_to, internal=internal)


def seeded(store, env):
    rec = Recorder(store_getter=lambda: store, session_env=env)
    link = Linker(store_getter=lambda: store, platforms=lambda: ["telegram"])
    env["HERMES_SESSION_MESSAGE_ID"] = "4810"
    rec.on_post_llm_call(conversation_history=fx.OPEN_WEIGHT, assistant_response="Monday.", platform="telegram")
    link.on_platform_event(platform="telegram", event_type="final_delivered",
                           payload={"chat_id": "-100123", "session_key": env["HERMES_SESSION_KEY"],
                                    "inbound_message_id": "4810", "message_ids": ["5001", "5002"], "success": True})
    env["HERMES_SESSION_MESSAGE_ID"] = "4811"
    rec.on_post_llm_call(conversation_history=fx.SILENT_TURN, assistant_response="[SILENT]", platform="telegram")
    return Hinter(store_getter=lambda: store, platforms=lambda: ["telegram"])


def test_reply_to_own_message_gets_hint(store, env):
    h = seeded(store, env)
    out = h.on_pre_gateway_dispatch(event=ev("5002"), gateway=None, session_store=None)
    assert out["action"] == "rewrite"
    assert out["text"].startswith("@bot why did you say that?")
    assert 'recall_reasoning(message_id="5002")' in out["text"]
    assert "your message #5002" in out["text"]


def test_reply_to_skipped_message_gets_silent_hint(store, env):
    h = seeded(store, env)
    out = h.on_pre_gateway_dispatch(event=ev("4811", text="why didn't you answer this?"))
    assert "chose not to answer" in out["text"] and 'message_id="4811"' in out["text"]


def test_no_hint_for_answered_inbound_or_unknown_or_no_reply(store, env):
    h = seeded(store, env)
    assert h.on_pre_gateway_dispatch(event=ev("4810")) is None  # answered user message: not the bot's
    assert h.on_pre_gateway_dispatch(event=ev("777")) is None
    assert h.on_pre_gateway_dispatch(event=ev(None)) is None


def test_scoped_to_chat_and_platform(store, env):
    h = seeded(store, env)
    assert h.on_pre_gateway_dispatch(event=ev("5002", chat="-100999")) is None
    assert h.on_pre_gateway_dispatch(event=ev("5002", platform="discord")) is None


def test_internal_and_non_text_events_ignored(store, env):
    h = seeded(store, env)
    assert h.on_pre_gateway_dispatch(event=ev("5002", internal=True)) is None
    assert h.on_pre_gateway_dispatch(event=ev("5002", text=None)) is None


def test_not_added_twice(store, env):
    h = seeded(store, env)
    once = h.on_pre_gateway_dispatch(event=ev("5002"))["text"]
    assert h.on_pre_gateway_dispatch(event=ev("5002", text=once)) is None


def test_never_raises(env):
    h = Hinter(store_getter=lambda: (_ for _ in ()).throw(RuntimeError("db gone")), platforms=lambda: ["telegram"])
    assert h.on_pre_gateway_dispatch(event=ev("5002")) is None
