import json

import fixtures as fx
from reasoning_recall.linker import MATCH_WINDOW_S, Linker
from reasoning_recall.recall import Recall
from reasoning_recall.recorder import Recorder

SK = "agent:main:telegram:group:-100123"


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        self.t += 1
        return self.t


def setup(store, env):
    clock = Clock()
    rec = Recorder(store_getter=lambda: store, session_env=env, clock=clock)
    link = Linker(store_getter=lambda: store, platforms=lambda: ["telegram"], clock=clock)
    return rec, link, Recall(store_getter=lambda: store, session_env=env), clock


def record(rec, env, inbound, history=fx.OPEN_WEIGHT, response="I'd wait until Monday."):
    env["HERMES_SESSION_MESSAGE_ID"] = inbound
    rec.on_post_llm_call(conversation_history=history, assistant_response=response, platform="telegram")


def deliver(link, ids, inbound="4810", platform="telegram", **extra):
    payload = {"chat_id": "-100123", "thread_id": None, "session_key": SK, "inbound_message_id": inbound,
               "message_ids": ids, "success": True, **extra}
    link.on_platform_event(platform=platform, event_type="final_delivered", payload=payload)


def test_links_split_reply_and_marks_delivered(store, env):
    rec, link, recall, _ = setup(store, env)
    record(rec, env, "4810")
    deliver(link, ["5001", "5002"])
    turn = store.recent_turns("telegram", "-100123")[0]
    assert turn["status"] == "delivered"
    rows = store.conn.execute("select message_id, part from sent_messages order by part").fetchall()
    assert rows == [("5001", 0), ("5002", 1)]
    for mid in ("5001", "5002"):
        r = json.loads(recall.handle({"message_id": mid}))["results"][0]
        assert r["message_ids"] == ["5001", "5002"] and r["reply_text"] == "I'd wait until Monday."


def test_matches_by_inbound_id_not_just_newest(store, env):
    rec, link, _, _ = setup(store, env)
    record(rec, env, "10", response="first")
    record(rec, env, "11", response="second")
    deliver(link, ["600"], inbound="10")
    tid = store.conn.execute("select turn_id from sent_messages where message_id='600'").fetchone()[0]
    assert store.get_turn(tid)["final_text"] == "first"


def test_falls_back_to_newest_pending_in_session(store, env):
    rec, link, _, _ = setup(store, env)
    record(rec, env, "10", response="first")
    record(rec, env, "11", response="second")
    deliver(link, ["700"], inbound="999")  # batched inbound id that no turn recorded
    tid = store.conn.execute("select turn_id from sent_messages where message_id='700'").fetchone()[0]
    assert store.get_turn(tid)["final_text"] == "second"
    deliver(link, ["701"], inbound=None)
    tid = store.conn.execute("select turn_id from sent_messages where message_id='701'").fetchone()[0]
    assert store.get_turn(tid)["final_text"] == "first"  # "second" is already delivered


def test_silent_and_delivered_turns_are_not_relinked(store, env):
    rec, link, _, _ = setup(store, env)
    record(rec, env, "12", history=fx.SILENT_TURN, response="[SILENT]")
    deliver(link, ["800"], inbound="12")
    assert store.conn.execute("select count(*) from sent_messages").fetchone()[0] == 0
    assert store.recent_turns("telegram", "-100123")[0]["status"] == "silent"


def test_stale_pending_turn_is_not_matched(store, env):
    rec, link, _, clock = setup(store, env)
    record(rec, env, "4810")
    clock.t += MATCH_WINDOW_S + 10
    deliver(link, ["900"])
    assert store.conn.execute("select count(*) from sent_messages").fetchone()[0] == 0


def test_ignores_other_events_platforms_and_failures(store, env):
    rec, link, _, _ = setup(store, env)
    record(rec, env, "4810")
    link.on_platform_event(platform="telegram", event_type="message_edited", payload={"chat_id": "-100123"})
    deliver(link, ["1"], platform="discord")
    deliver(link, ["2"], success=False)
    deliver(link, [])
    assert store.conn.execute("select count(*) from sent_messages").fetchone()[0] == 0
    assert store.recent_turns("telegram", "-100123")[0]["status"] == "pending"


def test_other_chat_is_not_linked(store, env):
    rec, link, _, _ = setup(store, env)
    record(rec, env, "4810")
    link.on_platform_event(platform="telegram", event_type="final_delivered",
                           payload={"chat_id": "-100999", "session_key": SK, "inbound_message_id": "4810",
                                    "message_ids": ["5"], "success": True})
    assert store.conn.execute("select count(*) from sent_messages").fetchone()[0] == 0


def test_listener_never_raises(env):
    class Boom:
        lock = None
        def __getattr__(self, name):
            raise RuntimeError("db gone")
    link = Linker(store_getter=lambda: Boom(), platforms=lambda: ["telegram"])
    deliver(link, ["1"])  # must not raise


def test_last_n_includes_delivered(store, env):
    rec, link, recall, _ = setup(store, env)
    record(rec, env, "4810")
    deliver(link, ["5001"])
    r = json.loads(recall.handle({"last_n": 1}))["results"][0]
    assert r["message_ids"] == ["5001"]
