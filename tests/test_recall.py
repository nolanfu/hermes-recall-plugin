import json

import fixtures as fx
from conftest import FakeEnv
from reasoning_recall.recall import FULL_CAP, Recall
from reasoning_recall.recorder import Recorder


def setup(store, env):
    clock = iter(range(1_000, 10_000)).__next__
    rec = Recorder(store_getter=lambda: store, session_env=env, clock=lambda: float(clock()))
    return rec, Recall(store_getter=lambda: store, session_env=env)


def turn(rec, env, msg_id, history, response, user_message=None):
    env["HERMES_SESSION_MESSAGE_ID"] = msg_id
    rec.on_post_llm_call(conversation_history=history, assistant_response=response, platform="telegram",
                         model="claude-opus-5-5", user_message=user_message)


def call(recall, **args):
    return json.loads(recall.handle(args))


def seed(store, env):
    rec, recall = setup(store, env)
    turn(rec, env, "10", fx.OPEN_WEIGHT, "I'd wait until Monday.", "Sam: should we deploy on Friday?")
    turn(rec, env, "11", fx.TOOL_TURN, "Yes, staging is up.", "Is the staging server up?")
    turn(rec, env, "12", fx.SILENT_TURN, "[SILENT]", "Sam: lol")
    return rec, recall


def test_last_n_newest_first_excludes_silent_by_default(store, env):
    _, recall = seed(store, env)
    out = call(recall, last_n=5)
    assert out["lookup"] == "last_n"
    assert [r["reply_text"] for r in out["results"]] == ["Yes, staging is up.", "I'd wait until Monday."]


def test_last_n_defaults_to_one_and_clamps(store, env):
    _, recall = seed(store, env)
    assert len(call(recall)["results"]) == 1
    assert len(call(recall, last_n=999)["results"]) == 2
    assert len(call(recall, last_n="bogus")["results"]) == 1


def test_include_silent(store, env):
    _, recall = seed(store, env)
    out = call(recall, last_n=3, include_silent=True)
    first = out["results"][0]
    assert first["silent"] is True and first["reply_text"] is None
    assert first["replying_to"] == {"message_id": "12", "from": "Sam", "text": "Sam: lol"}
    assert "reasoning" not in first


def test_brief_lists_tools_without_reasoning(store, env):
    _, recall = seed(store, env)
    r = call(recall, last_n=1)["results"][0]
    assert r["tools_used"] == ["terminal"]
    assert "steps" not in r


def test_full_detail_has_steps_without_reasoning(store, env):
    _, recall = seed(store, env)
    r = call(recall, last_n=1, detail="full")["results"][0]
    assert r["steps"][0]["tool_calls"][0]["name"] == "terminal"
    assert r["steps"][1]["text"] == "Yes, staging is up."
    assert all(set(s) <= {"tool_calls", "text", "truncated"} for s in r["steps"])


def test_recorded_thinking_never_reaches_the_model(store, env):
    """The tool result goes back to the model: no recorded thinking may be in it, at any detail."""
    rec, recall = seed(store, env)
    thinking = ["Friday deploys are risky", "check staging health", "banter between members"]
    for detail in ("brief", "full"):
        for args in ({"last_n": 10, "include_silent": True}, {"query": "Monday"}, {"message_id": "12"}):
            raw = recall.handle({**args, "detail": detail})
            assert not any(t in raw for t in thinking), (detail, args)
            assert '"reasoning' not in raw


def test_full_detail_caps(store, env):
    rec, recall = setup(store, env)
    big = [{"role": "user", "content": "q"}] + [
        {"role": "assistant", "content": "", "reasoning": "x" * 4000,
         "tool_calls": [{"id": f"c{i}", "function": {"name": "t", "arguments": '{"a": "' + "z" * 400 + '"}'}}]}
        for i in range(100)
    ] + [{"role": "assistant", "content": "done"}]
    turn(rec, env, "20", big, "done")
    full = call(recall, last_n=1, detail="full")["results"][0]
    assert full["steps"][-1] == {"truncated": True}
    assert len(json.dumps(full["steps"])) < FULL_CAP * 4


def test_query_matches_reply_and_inbound_text(store, env):
    _, recall = seed(store, env)
    assert [r["reply_text"] for r in call(recall, query="Monday")["results"]] == ["I'd wait until Monday."]
    assert [r["replying_to"]["message_id"] for r in call(recall, query="staging server")["results"]] == ["11"]
    # Silent turns are searchable by the skipped message only with include_silent.
    assert call(recall, query="lol")["results"] == []
    assert call(recall, query="lol", include_silent=True)["results"][0]["silent"] is True


def test_query_with_fts_syntax_is_safe(store, env):
    _, recall = seed(store, env)
    out = call(recall, query='deploy" OR * NEAR( -')
    assert "error" not in out
    assert call(recall, query="!!!")["results"] == []


def test_message_id_finds_sent_reply(store, env):
    _, recall = seed(store, env)
    tid = store.recent_turns("telegram", "-100123")[2]["turn_id"]  # the Friday turn
    store.conn.executemany("insert into sent_messages values ('telegram','-100123',?,?,?)",
                           [("4820", tid, 0), ("4821", tid, 1)])
    store.conn.commit()
    r = call(recall, message_id="4820")["results"][0]
    assert r["reply_text"] == "I'd wait until Monday."
    assert r["message_ids"] == ["4820", "4821"]
    assert call(recall, message_id="4821")["results"][0]["message_ids"] == ["4820", "4821"]


def test_message_id_finds_skipped_message(store, env):
    _, recall = seed(store, env)
    r = call(recall, message_id="12")["results"][0]
    assert r["silent"] is True and r["replying_to"]["text"] == "Sam: lol"


def test_scoped_to_current_chat(store, env):
    _, recall = seed(store, env)
    tid = store.recent_turns("telegram", "-100123")[0]["turn_id"]
    store.conn.execute("insert into sent_messages values ('telegram','-100123','4830',?,0)", (tid,))
    store.conn.commit()
    other = FakeEnv(env)
    other["HERMES_SESSION_CHAT_ID"] = "-100999"
    r2 = Recall(store_getter=lambda: store, session_env=other)
    assert call(r2, message_id="4830")["results"] == []
    assert call(r2, message_id="12")["results"] == []
    assert call(r2, last_n=10, include_silent=True)["results"] == []
    assert call(r2, query="Monday")["results"] == []
    other["HERMES_SESSION_CHAT_ID"], other["HERMES_SESSION_PLATFORM"] = "-100123", "discord"
    assert call(r2, last_n=10)["results"] == []


def test_no_chat_context(store, env):
    _, recall = seed(store, env)
    env["HERMES_SESSION_CHAT_ID"] = ""
    assert "error" in call(recall, last_n=1)


def test_empty_result_note(store, env):
    _, recall = setup(store, env)
    out = call(recall, last_n=3)
    assert out["results"] == [] and "No matching" in out["note"]


def test_handler_never_raises(env):
    class Boom:
        def __getattr__(self, name):
            raise RuntimeError("db gone")
    recall = Recall(store_getter=lambda: Boom(), session_env=env)
    assert "error" in json.loads(recall.handle({"last_n": 1}))


def test_like_fallback_without_fts(store, env):
    _, recall = seed(store, env)
    store.fts = False
    assert [r["reply_text"] for r in call(recall, query="Monday")["results"]] == ["I'd wait until Monday."]
