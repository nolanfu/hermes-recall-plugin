import copy
import json

from reasoning_recall.notes import OutputStash, make_transform, reply_hash
from reasoning_recall.recorder import Recorder
from reasoning_recall.reinsert import Reinserter, detect_shape, match_turns

KEY = "agent:main:telegram:group:-100123"


class Clock:
    def __init__(self):
        self.t = 1765115000.0

    def __call__(self):
        self.t += 60
        return self.t


def record(store, env, clock, raw, turn_id):
    """Run a reply through the transform and recorder like Hermes does; return the stored text."""
    stash = OutputStash()
    final = make_transform(stash)(response_text=raw, session_id="sess", turn_id=turn_id) or raw
    Recorder(store_getter=lambda: store, session_env=env, output_stash=stash, clock=clock).on_post_llm_call(
        session_id="sess", turn_id=turn_id, platform="telegram", model="m",
        conversation_history=[{"role": "user", "content": "q"}, {"role": "assistant", "content": final}],
        assistant_response=final)
    return final


def reinserter(store, env):
    return Reinserter(store_getter=lambda: store, session_env=env)


def anthropic_request(history, current_user="now what?", tail=()):
    msgs = []
    for user, reply in history:
        msgs.append({"role": "user", "content": [{"type": "text", "text": user}]})
        msgs.append({"role": "assistant", "content": [{"type": "text", "text": reply}]})
    msgs.append({"role": "user", "content": [{"type": "text", "text": current_user}]})
    msgs.extend(tail)
    return {"model": "claude-sonnet-4-6", "system": [{"type": "text", "text": "soul"}], "messages": msgs,
            "max_tokens": 1000}


def apply(r, request, api_mode="anthropic_messages"):
    out = r.on_llm_request(request=copy.deepcopy(request), api_mode=api_mode, platform="telegram")
    return out["request"] if out else None


# -- Anthropic ---------------------------------------------------------------------------------

def test_note_lands_on_its_own_reply(store, env):
    c = Clock()
    a = record(store, env, c, "Monday works.<note>Promised Sam a checklist.</note>", "t1")
    b = record(store, env, c, "Sounds good.", "t2")
    req = anthropic_request([("when?", a), ("ok?", b)])
    out = apply(reinserter(store, env), req)
    first, second = out["messages"][1], out["messages"][3]
    assert first["content"][0] == {"type": "text", "text": "Monday works."}
    assert first["content"][1]["text"].startswith('<private_note written_at="')
    assert "Promised Sam a checklist.</private_note>" in first["content"][1]["text"]
    assert second == req["messages"][3]
    assert out["messages"][4] == req["messages"][4] and out["system"] == req["system"]


def test_string_content_becomes_blocks(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.<note>n</note>", "t1")
    req = anthropic_request([])
    req["messages"] = [{"role": "user", "content": "q"}, {"role": "assistant", "content": a},
                       {"role": "user", "content": "next"}]
    out = apply(reinserter(store, env), req)
    assert out["messages"][1]["content"][0] == {"type": "text", "text": "Hi."}
    assert "<private_note" in out["messages"][1]["content"][1]["text"]


def test_cache_control_moves_to_the_note(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.<note>n</note>", "t1")
    req = anthropic_request([("q", a)])
    req["messages"][1]["content"][0]["cache_control"] = {"type": "ephemeral"}
    out = apply(reinserter(store, env), req)
    blocks = out["messages"][1]["content"]
    assert "cache_control" not in blocks[0] and blocks[1]["cache_control"] == {"type": "ephemeral"}


def test_current_turn_untouched(store, env):
    """The in-flight tool loop (after the last real user message) is never modified, even when an
    interim message's text matches a stored reply."""
    c = Clock()
    a = record(store, env, c, "Checking.<note>n</note>", "t1")
    tail = [
        {"role": "assistant", "content": [{"type": "text", "text": "Checking."},
                                          {"type": "tool_use", "id": "tu1", "name": "terminal", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "ok"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Checking."}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu2", "content": "ok"}]},
    ]
    req = anthropic_request([("q", a)], tail=tail)
    out = apply(reinserter(store, env), req)
    assert len(out["messages"][1]["content"]) == 2
    assert out["messages"][3:] == req["messages"][3:]


def test_tool_call_steps_never_match(store, env):
    c = Clock()
    a = record(store, env, c, "Let me look.<note>n</note>", "t1")
    req = anthropic_request([])
    req["messages"] = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": [{"type": "text", "text": a},
                                          {"type": "tool_use", "id": "x", "name": "t", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": "r"}]},
        {"role": "user", "content": "next"},
    ]
    assert apply(reinserter(store, env), req) is None


def test_duplicates_match_from_the_newest_end(store, env):
    c = Clock()
    record(store, env, c, "ok<note>oldest, compacted away</note>", "t1")
    record(store, env, c, "ok", "t2")
    record(store, env, c, "ok<note>newest</note>", "t3")
    # History after compaction only has the last two "ok" replies.
    req = anthropic_request([("a", "ok"), ("b", "ok")])
    out = apply(reinserter(store, env), req)
    assert len(out["messages"][1]["content"]) == 1
    assert "newest" in out["messages"][3]["content"][1]["text"]


def test_match_turns_alignment():
    stored = [{"turn_id": f"t{i}", "reply_hash": "h"} for i in range(3)] + [{"turn_id": "x", "reply_hash": "g"}]
    assert match_turns([(1, "h"), (5, "h"), (7, "g"), (9, "z")], stored) == {1: "t1", 5: "t2", 7: "x"}


def test_other_chat_and_session_key_isolated(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.<note>secret to this chat</note>", "t1")
    env["HERMES_SESSION_CHAT_ID"] = "-999"
    env["HERMES_SESSION_KEY"] = "agent:main:telegram:group:-999"
    assert apply(reinserter(store, env), anthropic_request([("q", a)])) is None


def test_falls_back_to_chat_without_session_key(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.<note>n</note>", "t1")
    env["HERMES_SESSION_KEY"] = ""
    assert apply(reinserter(store, env), anthropic_request([("q", a)])) is not None


def test_platform_not_recorded_passes_through(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.<note>n</note>", "t1")
    r = reinserter(store, env)
    assert r.on_llm_request(request=anthropic_request([("q", a)]), api_mode="anthropic_messages",
                            platform="discord") is None


def test_silent_reply_note_reinserted(store, env):
    c = Clock()
    s = record(store, env, c, "<note>Just banter; stayed out.</note>", "t1")
    assert s == "[SILENT]"
    out = apply(reinserter(store, env), anthropic_request([("lol", s)]))
    assert "stayed out" in out["messages"][1]["content"][1]["text"]


def test_cache_prefix_stable_across_turns(store, env):
    """Turn N's request and turn N+1's request render the shared history byte-identically."""
    c = Clock()
    r = reinserter(store, env)
    a = record(store, env, c, "One.<note>n1</note>", "t1")
    b = record(store, env, c, "Two.", "t2")
    req_n = apply(r, anthropic_request([("q1", a), ("q2", b)], current_user="q3"))
    d = record(store, env, c, "Three.<note>n3</note>", "t3")
    req_n1 = apply(r, anthropic_request([("q1", a), ("q2", b), ("q3", d)], current_user="q4"))
    shared = len(req_n["messages"]) - 1  # everything before turn N's in-flight user message
    dump = lambda msgs: json.dumps(msgs, sort_keys=True)  # noqa: E731
    assert dump(req_n["messages"][:shared]) == dump(req_n1["messages"][:shared])
    assert dump(req_n["messages"][shared]) == dump(req_n1["messages"][shared])  # the q3 user message
    assert "n3" in req_n1["messages"][5]["content"][1]["text"]
    # And the same request twice renders identically.
    assert dump(apply(r, anthropic_request([("q1", a), ("q2", b)], current_user="q3"))) == dump(req_n)


def test_no_notes_returns_none(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.", "t1")
    assert apply(reinserter(store, env), anthropic_request([("q", a)])) is None


def test_errors_never_raise(store, env):
    class Broken:
        lock = None
    r = Reinserter(store_getter=lambda: Broken(), session_env=env)
    req = anthropic_request([("q", "Hi.")])
    assert r.on_llm_request(request=req, api_mode="anthropic_messages", platform="telegram") is None


# -- OpenAI Chat Completions -------------------------------------------------------------------

def test_chat_completions_string_content(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.<note>n</note>", "t1")
    req = {"model": "gpt", "messages": [
        {"role": "system", "content": "soul"},
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": a},
        {"role": "user", "content": "next"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "r"},
    ]}
    out = apply(reinserter(store, env), req, api_mode="chat_completions")
    assert out["messages"][2]["content"].startswith("Hi.\n\n<private_note")
    assert out["messages"][3:] == req["messages"][3:]


def test_chat_completions_list_content(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.<note>n</note>", "t1")
    req = {"messages": [{"role": "user", "content": "q"},
                        {"role": "assistant", "content": [{"type": "text", "text": a}]},
                        {"role": "user", "content": "next"}]}
    out = apply(reinserter(store, env), req, api_mode="chat_completions")
    assert out["messages"][1]["content"][1]["type"] == "text"


# -- Codex Responses ---------------------------------------------------------------------------

def test_codex_input_items(store, env):
    c = Clock()
    a = record(store, env, c, "Hi.<note>n</note>", "t1")
    b = record(store, env, c, "Yo.<note>m</note>", "t2")
    req = {"model": "gpt-5", "instructions": "soul", "input": [
        {"role": "user", "content": "q"},
        {"type": "reasoning", "encrypted_content": "xyz"},
        {"type": "message", "role": "assistant", "id": "msg_1", "status": "completed",
         "content": [{"type": "output_text", "text": a}]},
        {"role": "user", "content": [{"type": "input_text", "text": "q2"}]},
        {"role": "assistant", "content": b},
        {"role": "user", "content": "q3"},
        {"type": "function_call", "call_id": "c", "name": "t", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c", "output": "r"},
    ]}
    out = apply(reinserter(store, env), req, api_mode="codex_responses")
    item = out["input"][2]
    assert item["id"] == "msg_1" and item["content"][1]["type"] == "output_text"
    assert "<private_note" in item["content"][1]["text"]
    assert out["input"][4]["content"].startswith("Yo.\n\n<private_note")
    assert out["input"][5:] == req["input"][5:] and out["input"][1] == req["input"][1]


# -- shape detection ---------------------------------------------------------------------------

def test_unknown_shapes_pass_through(store, env):
    c = Clock()
    record(store, env, c, "Hi.<note>n</note>", "t1")
    r = reinserter(store, env)
    assert r.on_llm_request(request={"prompt": "x"}, api_mode="", platform="telegram") is None
    req = anthropic_request([("q", "Hi.")])
    assert r.on_llm_request(request=req, api_mode="bedrock_converse", platform="telegram") is None
    assert detect_shape({"input": []}).key == "input"
    assert detect_shape({"messages": [], "system": "s"}).note_type == "text_block_always"
    assert detect_shape({"messages": []}).note_type == "text"
    assert reply_hash("Hi.")  # sanity
