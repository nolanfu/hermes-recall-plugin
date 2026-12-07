import json

import fixtures as fx
from reasoning_recall.notes import OutputStash, TurnOutput, make_transform
from reasoning_recall.rationale import split_rationale
from reasoning_recall.recall import Recall
from reasoning_recall.recorder import Recorder


def test_split_basic():
    text, r = split_rationale("Ship Monday.\n\n<rationale>Friday has no on-call cover.</rationale>")
    assert text == "Ship Monday." and r == "Friday has no on-call cover."


def test_split_multiple_case_and_unclosed():
    text, r = split_rationale("<RATIONALE>a</RATIONALE>Hi <rationale>b</rationale> there<rationale>c cut off")
    assert text == "Hi  there" and r == "a\n\nb\n\nc cut off"


def test_split_without_block_is_unchanged():
    assert split_rationale("plain reply") == ("plain reply", None)


def test_transform_strips_and_stashes():
    stash = OutputStash()
    f = make_transform(stash)
    out = f(response_text="Yes.\n<rationale>Because.</rationale>", session_id="s", turn_id="t1", model="m")
    assert out == "Yes."
    assert stash.pop("s", "t1").rationale == "Because." and stash.pop("s", "t1") is None


def test_transform_leaves_other_replies_alone():
    f = make_transform(OutputStash())
    assert f(response_text="no block here", session_id="s", turn_id="t") is None
    assert f(response_text=None) is None


def test_rationale_only_reply_becomes_silent():
    f = make_transform(OutputStash())
    assert f(response_text="<rationale>Banter, no reply needed.</rationale>", session_id="s", turn_id="t") == "[SILENT]"


def test_stash_is_bounded():
    s = OutputStash()
    for i in range(OutputStash.MAX + 5):
        s.put("s", i, TurnOutput(rationale="r"))
    assert s.pop("s", 0) is None and s.pop("s", OutputStash.MAX + 4).rationale == "r"


def test_end_to_end_with_recorder_and_recall(store, env):
    stash = OutputStash()
    transform = make_transform(stash)
    rec = Recorder(store_getter=lambda: store, session_env=env, output_stash=stash,
                   redact=lambda s: s.replace("hunter2", "«redacted»"))
    raw = "I'd wait until Monday.\n<rationale>Nobody on call Friday; password hunter2 is irrelevant.</rationale>"
    final = transform(response_text=raw, session_id="sess", turn_id="t9")
    hist = fx.OPEN_WEIGHT[:-1] + [dict(fx.OPEN_WEIGHT[-1], content=final)]
    rec.on_post_llm_call(session_id="sess", turn_id="t9", conversation_history=hist, assistant_response=final,
                         platform="telegram", model="claude-opus-5-5")
    row = store.recent_turns("telegram", "-100123")[0]
    assert row["final_text"] == "I'd wait until Monday."
    assert "<rationale" not in row["trace_json"]
    assert row["rationale"] == "Nobody on call Friday; password «redacted» is irrelevant."
    out = json.loads(Recall(store_getter=lambda: store, session_env=env).handle({"query": "on call"}))
    assert out["results"][0]["rationale"].startswith("Nobody on call Friday")


def test_silent_with_rationale(store, env):
    stash = OutputStash()
    final = make_transform(stash)(response_text="[SILENT]\n<rationale>Members joking.</rationale>",
                                  session_id="s", turn_id="t")
    rec = Recorder(store_getter=lambda: store, session_env=env, output_stash=stash)
    rec.on_post_llm_call(session_id="s", turn_id="t", conversation_history=fx.SILENT_TURN,
                         assistant_response=final, platform="telegram")
    row = store.recent_turns("telegram", "-100123")[0]
    assert row["status"] == "silent" and row["rationale"] == "Members joking."
