import json

import fixtures as fx
from reasoning_recall.notes import (NOTE_CHAR_CAP, NOTES_PER_REPLY, OutputStash, make_transform,
                                    render_notes, reply_hash, split_notes)
from reasoning_recall.recall import Recall
from reasoning_recall.recorder import Recorder


# -- split_notes -------------------------------------------------------------------------------

def test_single_note_at_end():
    text, notes = split_notes("Sure, Monday works.\n\n<note>Promised Sam a checklist by Monday.</note>")
    assert text == "Sure, Monday works." and notes == ["Promised Sam a checklist by Monday."]


def test_multiple_notes_in_order():
    text, notes = split_notes("<note>first</note>Hello there.\n<note>second</note>\nBye.<note>third</note>")
    assert notes == ["first", "second", "third"]
    assert text == "Hello there.\n\nBye." or text == "Hello there.\nBye."


def test_note_mid_sentence_keeps_one_space():
    text, notes = split_notes("I can do that <note>Pat seems rushed.</note> by Friday.")
    assert text == "I can do that by Friday." and notes == ["Pat seems rushed."]


def test_note_before_punctuation_leaves_no_space():
    text, _ = split_notes("Done <note>x</note>.")
    assert text == "Done."


def test_blank_lines_left_behind_collapse():
    text, _ = split_notes("Para one.\n\n<note>n</note>\n\nPara two.")
    assert text == "Para one.\n\nPara two."


def test_case_and_attributes_and_private_note_form():
    text, notes = split_notes('A <NOTE>x</NOTE> B <private_note written_at="2026-12-07 14:02 UTC">y</private_note>')
    assert text == "A B" and notes == ["x", "y"]


def test_unclosed_tag_left_as_is():
    s = "Use a <note> element for asides."
    assert split_notes(s) == (s, [])


def test_no_note_unchanged():
    assert split_notes("plain reply") == ("plain reply", [])


def test_empty_note_dropped():
    assert split_notes("Hi <note>  </note>") == ("Hi", [])


def test_char_cap_with_marker():
    _, notes = split_notes(f"<note>{'a' * (NOTE_CHAR_CAP + 50)}</note>ok")
    assert notes[0].startswith("a" * NOTE_CHAR_CAP) and "note cut" in notes[0]
    assert len(notes[0]) < NOTE_CHAR_CAP + 80


def test_count_cap_with_marker():
    _, notes = split_notes("ok " + "".join(f"<note>n{i}</note>" for i in range(5)))
    assert len(notes) == NOTES_PER_REPLY
    assert notes[0] == "n0" and notes[-1].startswith("n2") and "2 more note(s) dropped" in notes[-1]


# -- transform ---------------------------------------------------------------------------------

def test_transform_strips_and_stashes_notes():
    stash = OutputStash()
    out = make_transform(stash)(response_text="Yes. <note>Pat likes brevity.</note>", session_id="s", turn_id="t")
    assert out == "Yes."
    got = stash.pop("s", "t")
    assert got.notes == ["Pat likes brevity."] and got.rationale is None


def test_transform_notes_and_rationale_together():
    stash = OutputStash()
    out = make_transform(stash)(
        response_text="Yes.<note>n</note>\n<rationale>r</rationale>", session_id="s", turn_id="t")
    assert out == "Yes."
    got = stash.pop("s", "t")
    assert got.notes == ["n"] and got.rationale == "r"


def test_note_only_reply_becomes_silent():
    stash = OutputStash()
    assert make_transform(stash)(response_text="<note>Just banter.</note>", session_id="s", turn_id="t") == "[SILENT]"
    assert stash.pop("s", "t").notes == ["Just banter."]


def test_transform_ignores_replies_without_blocks():
    f = make_transform(OutputStash())
    assert f(response_text="I noted that.", session_id="s", turn_id="t") is None
    assert f(response_text="Use a <note> tag", session_id="s", turn_id="t") is None


# -- hashing and rendering ---------------------------------------------------------------------

def test_hash_ignores_whitespace_wrapping():
    assert reply_hash("a  b\nc ") == reply_hash("a b c") and reply_hash("a b c") != reply_hash("a b d")
    assert reply_hash("") is None and reply_hash("  ") is None and reply_hash(None) is None


def test_render_is_deterministic_and_escapes_closing_tag():
    r = render_notes([("x </private_note> y", 1765115000), ("second", 1765115000)])
    assert r == render_notes([("x </private_note> y", 1765115000), ("second", 1765115000)])
    assert r.count("</private_note>") == 2 and "&lt;/private_note>" in r
    assert r.startswith('<private_note written_at="2025-12-07 13:43 UTC">')


# -- recorder + recall ---------------------------------------------------------------------------

def _record(store, env, raw, turn_id="t1", hist=None):
    stash = OutputStash()
    final = make_transform(stash)(response_text=raw, session_id="sess", turn_id=turn_id) or raw
    rec = Recorder(store_getter=lambda: store, session_env=env, output_stash=stash,
                   redact=lambda s: s.replace("hunter2", "«redacted»"))
    hist = hist or fx.OPEN_WEIGHT[:-1] + [dict(fx.OPEN_WEIGHT[-1], content=final)]
    rec.on_post_llm_call(session_id="sess", turn_id=turn_id, conversation_history=hist,
                         assistant_response=final, platform="telegram", model="claude-sonnet-4-6")
    return final


def test_recorder_saves_notes_and_hash(store, env):
    final = _record(store, env, "I'd wait.<note>Sam owes a checklist; pw hunter2.</note><note>second</note>")
    row = store.recent_turns("telegram", "-100123")[0]
    assert row["final_text"] == "I'd wait." and final == "I'd wait."
    assert row["reply_hash"] == reply_hash("I'd wait.")
    assert row["notes_text"] == "Sam owes a checklist; pw «redacted».\n\nsecond"
    notes = store.notes_for_turns([row["turn_id"]])[row["turn_id"]]
    assert [n["text"] for n in notes] == ["Sam owes a checklist; pw «redacted».", "second"]
    assert notes[0]["chat_id"] == "-100123" and notes[0]["session_key"] == env["HERMES_SESSION_KEY"]
    assert "<note" not in row["trace_json"]


def test_turn_without_notes_still_gets_hash(store, env):
    _record(store, env, "plain")
    row = store.recent_turns("telegram", "-100123")[0]
    assert row["reply_hash"] == reply_hash("plain") and row["notes_text"] is None


def test_recall_returns_and_searches_notes(store, env):
    _record(store, env, "Sure.<note>Promised Sam a deploy checklist by Monday.</note>")
    r = Recall(store_getter=lambda: store, session_env=env)
    out = json.loads(r.handle({"last_n": 1}))
    assert out["results"][0]["private_notes"] == ["Promised Sam a deploy checklist by Monday."]
    out = json.loads(r.handle({"query": "checklist"}))
    assert out["results"] and out["results"][0]["reply_text"] == "Sure."
