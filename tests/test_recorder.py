import json

from reasoning_recall.recorder import Recorder

import fixtures as fx


def make(store, env, **kw):
    clock = iter(range(1_000, 10_000)).__next__
    return Recorder(store_getter=lambda: store, session_env=env, clock=lambda: float(clock()), **kw)


def call(rec, history, response, **kw):
    kw.setdefault("platform", "telegram")
    kw.setdefault("model", "claude-opus-5-5")
    kw.setdefault("session_id", "sess-1")
    rec.on_post_llm_call(conversation_history=history, assistant_response=response, **kw)


def test_records_claude_turn(store, env):
    rec = make(store, env)
    call(rec, fx.CLAUDE_SUMMARY, "Here's the summary: we agreed to ship Monday.",
         user_message="Pat: can you summarize the thread?", turn_id="t-7")
    rows = store.recent_turns("telegram", "-100123")
    assert len(rows) == 1
    r = rows[0]
    assert r["status"] == "pending"
    assert r["reasoning_kind"] == "summary"
    assert r["chat_id"] == "-100123"
    assert r["session_key"] == "agent:main:telegram:group:-100123"
    assert r["session_id"] == "sess-1"
    assert r["inbound_msg_id"] == "4810"
    assert r["inbound_text"] == "Pat: can you summarize the thread?"
    assert r["actor_id"] == "555" and r["actor_name"] == "Sam"
    assert r["hermes_turn_id"] == "t-7"
    assert r["final_uid"] == "uid-claude-1"
    assert r["model"] == "claude-opus-5-5"
    steps = json.loads(r["trace_json"])
    assert "Monday ship date" in steps[0]["reasoning"]


def test_silent_turn_marked_silent(store, env):
    rec = make(store, env)
    call(rec, fx.SILENT_TURN, "[SILENT]", user_message="Sam: lol")
    r = store.recent_turns("telegram", "-100123")[0]
    assert r["status"] == "silent"
    assert r["inbound_msg_id"] == "4810"
    assert r["inbound_text"] == "Sam: lol"
    assert "banter" in json.loads(r["trace_json"])[0]["reasoning"]


def test_tool_turn_trace_persisted(store, env):
    rec = make(store, env)
    call(rec, fx.TOOL_TURN, "Yes, staging is up.", user_message="Is the staging server up?")
    steps = json.loads(store.recent_turns("telegram", "-100123")[0]["trace_json"])
    assert steps[0]["tool_calls"][0]["name"] == "terminal"
    assert steps[0]["reasoning"]


def test_other_platforms_skipped(store, env):
    rec = make(store, env)
    call(rec, fx.OPEN_WEIGHT, "x", platform="cli")
    call(rec, fx.OPEN_WEIGHT, "x", platform="discord")
    assert store.recent_turns("telegram", "-100123") == []


def test_platform_setting_widens_recording(store, env):
    env["HERMES_SESSION_CHAT_ID"] = "chan-9"
    rec = make(store, env, platforms=lambda: ["telegram", "discord"])
    call(rec, fx.OPEN_WEIGHT, "x", platform="discord")
    assert len(store.recent_turns("discord", "chan-9")) == 1


def test_platform_falls_back_to_session_env(store, env):
    rec = make(store, env)
    call(rec, fx.OPEN_WEIGHT, "x", platform="")
    assert len(store.recent_turns("telegram", "-100123")) == 1


def test_no_chat_id_skips(store, env):
    env["HERMES_SESSION_CHAT_ID"] = ""
    rec = make(store, env)
    call(rec, fx.OPEN_WEIGHT, "x")
    assert store.conn.execute("select count(*) from turns").fetchone()[0] == 0


def test_actor_falls_back_to_user_vars(store, env):
    del env["HERMES_SESSION_ACTOR_ID"], env["HERMES_SESSION_ACTOR_NAME"]
    env["HERMES_SESSION_USER_ID"], env["HERMES_SESSION_USER_NAME"] = "777", "Lee"
    rec = make(store, env)
    call(rec, fx.OPEN_WEIGHT, "x")
    r = store.recent_turns("telegram", "-100123")[0]
    assert (r["actor_id"], r["actor_name"]) == ("777", "Lee")


def test_hook_never_raises(env):
    class Boom:
        def insert_turn(self, row):
            raise RuntimeError("disk full")
    rec = Recorder(store_getter=lambda: Boom(), session_env=env)
    rec.on_post_llm_call(conversation_history=fx.OPEN_WEIGHT, assistant_response="x",
                         platform="telegram")  # must not raise


def test_env_errors_are_tolerated(store):
    def broken_env(name, default=""):
        raise LookupError(name)
    rec = Recorder(store_getter=lambda: store, session_env=broken_env)
    rec.on_post_llm_call(conversation_history=fx.OPEN_WEIGHT, assistant_response="x", platform="telegram")
    assert store.conn.execute("select count(*) from turns").fetchone()[0] == 0


def test_accepts_unknown_kwargs(store, env):
    rec = make(store, env)
    call(rec, fx.OPEN_WEIGHT, "x", side_question_token=None, review_signals={}, task_id="t", new_kw=1)
    assert len(store.recent_turns("telegram", "-100123")) == 1


def test_final_text_redacted(store, env):
    rec = make(store, env, redact=lambda s: s.replace("hunter2", "«redacted»"))
    call(rec, fx.NO_REASONING, "the password is hunter2")
    assert store.recent_turns("telegram", "-100123")[0]["final_text"] == "the password is «redacted»"


def test_unique_turn_ids_and_newest_first(store, env):
    rec = make(store, env)
    call(rec, fx.OPEN_WEIGHT, "first")
    call(rec, fx.NO_REASONING, "second")
    rows = store.recent_turns("telegram", "-100123")
    assert [r["final_text"] for r in rows] == ["second", "first"]
    assert rows[0]["turn_id"] != rows[1]["turn_id"]
