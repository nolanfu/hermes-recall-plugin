import json
from types import SimpleNamespace

from reasoning_recall.hinter import Hinter
from reasoning_recall.why import TELEGRAM_LIMIT, WhyCommand, is_why_command, why_args


def src(chat="-5", platform="telegram"):
    return SimpleNamespace(platform=SimpleNamespace(value=platform), chat_id=chat)


def _seed(store):
    store.insert_turn({"turn_id": "a", "platform": "telegram", "chat_id": "-5", "created_at": 100.0,
                       "inbound_msg_id": "40", "actor_name": "Sam", "inbound_text": "can you send the checklist?",
                       "final_text": "Yes, by Monday.", "status": "pending", "reasoning_kind": "summary",
                       "rationale": "Sam asked directly.",
                       "notes_text": "Promised Sam a checklist by Monday.\nSam seemed stressed.",
                       "trace_json": json.dumps([{"reasoning": "Sam wants the list; Monday is realistic."}])},
                      [{"turn_id": "a", "idx": 0, "platform": "telegram", "chat_id": "-5",
                        "text": "Promised Sam a checklist by Monday.", "created_at": 100.0},
                       {"turn_id": "a", "idx": 1, "platform": "telegram", "chat_id": "-5",
                        "text": "Sam seemed stressed.", "created_at": 100.0}])
    store.conn.execute("insert into sent_messages values ('telegram','-5','50','a',0)")
    store.insert_turn({"turn_id": "b", "platform": "telegram", "chat_id": "-5", "created_at": 200.0,
                       "inbound_msg_id": "41", "actor_name": "Pat", "inbound_text": "lol",
                       "final_text": "[SILENT]", "status": "silent", "trace_json": "[]"})
    store.insert_turn({"turn_id": "c", "platform": "telegram", "chat_id": "-9", "created_at": 300.0,
                       "final_text": "other chat", "status": "pending", "notes_text": "secret elsewhere"},
                      [{"turn_id": "c", "idx": 0, "platform": "telegram", "chat_id": "-9",
                        "text": "secret elsewhere", "created_at": 300.0}])
    store.conn.commit()
    return WhyCommand(store_getter=lambda: store)


def test_latest_turn_by_default(store):
    out = _seed(store).handle("", source=src())
    assert out.startswith("Stayed silent at 1970-01-01 00:03 UTC")
    assert "Answering Pat: lol" in out and "No notes on this turn." in out
    assert "secret elsewhere" not in out


def test_by_message_id_shows_notes_rationale_and_thinking(store):
    out = _seed(store).handle("50", source=src())
    assert "Answering Sam: can you send the checklist?" in out
    assert "Reply: Yes, by Monday." in out
    assert "• Promised Sam a checklist by Monday.\n• Sam seemed stressed." in out
    assert "Rationale: Sam asked directly." in out
    assert "Thinking (summary): Sam wants the list" in out


def test_inbound_message_id_and_search(store):
    why = _seed(store)
    assert "Answering Pat" in why.handle("41", source=src())
    assert "Promised Sam" in why.handle("checklist", source=src())
    assert why.handle("nothing matches zzz", source=src()).startswith("Nothing recorded for")


def test_scoped_to_chat(store):
    why = _seed(store)
    assert why.handle("50", source=src(chat="-9")) == "Nothing recorded for message 50 in this chat."
    assert why.handle("secret", source=src()).startswith("Nothing recorded")
    assert why.handle("", source=src(platform="discord")).startswith("Nothing recorded")
    assert why.handle("", source=None) == "/why only works inside a chat."


def test_long_output_capped(store):
    why = _seed(store)
    store.insert_turn({"turn_id": "d", "platform": "telegram", "chat_id": "-5", "created_at": 400.0,
                       "final_text": "x", "status": "pending", "rationale": "r" * 9000})
    store.conn.commit()
    assert len(why.handle("", source=src())) == TELEGRAM_LIMIT


def test_handler_never_raises():
    class Boom:
        def __getattr__(self, name):
            raise RuntimeError("db gone")
    assert "Couldn't read" in WhyCommand(store_getter=lambda: Boom()).handle("", source=src())


def test_command_parsing():
    assert is_why_command("/why") and is_why_command("/why@my_bot 12") and is_why_command("  /WHY x")
    assert not is_why_command("/whynot") and not is_why_command("why?")
    assert why_args("/why@my_bot 12") == "12" and why_args("/why") == ""


def ev(reply_to, text, chat="-5"):
    return SimpleNamespace(source=src(chat), text=text, reply_to_message_id=reply_to, internal=False)


def test_hinter_points_reply_why_at_replied_message(store):
    _seed(store)
    h = Hinter(store_getter=lambda: store, platforms=lambda: ["telegram"])
    assert h.on_pre_gateway_dispatch(event=ev("50", "/why")) == {"action": "rewrite", "text": "/why 50"}
    assert h.on_pre_gateway_dispatch(event=ev("50", "/why@my_bot")) == {"action": "rewrite", "text": "/why 50"}
    assert h.on_pre_gateway_dispatch(event=ev("50", "/why 41")) is None
    # Other commands never get the hint appended (it would become their arguments).
    assert h.on_pre_gateway_dispatch(event=ev("50", "/status")) is None
    assert "recall_reasoning" in h.on_pre_gateway_dispatch(event=ev("50", "why?"))["text"]


def test_register_adds_why_command(tmp_path, monkeypatch):
    import reasoning_recall as plugin
    from reasoning_recall.store import open_store
    db = open_store(tmp_path / "x.db")
    monkeypatch.setattr(plugin._registry, "get", lambda path=None: db)
    calls = {}

    class Ctx:
        def get_config(self, key, default=None):
            return default
        def redact_text(self, t):
            return t
        def register_hook(self, *a, **k): pass
        def register_middleware(self, *a, **k): pass
        def register_tool(self, *a, **k): pass
        def register_cli_command(self, *a, **k): pass
        def register_command(self, name, handler, **k):
            calls[name] = (handler, k)

    plugin.register(Ctx())
    handler, kw = calls["why"]
    assert kw["args_hint"] and "no model call" in kw["description"]
    assert handler("", source=src()) == "Nothing recorded for the latest turn in this chat."
