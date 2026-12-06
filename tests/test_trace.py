import json

from reasoning_recall.trace import (
    ARGS_CAP, TOOL_RESULT_CAP, build_trace, find_turn_start, is_silence, is_summary_model,
)

import fixtures as fx


def test_open_weight_full_reasoning():
    t = build_trace(fx.OPEN_WEIGHT, user_message="Sam: should we deploy on Friday?",
                    assistant_response="I'd wait until Monday.", model="qwen/qwen3-235b")
    assert t.reasoning_kind == "full"
    assert len(t.steps) == 1
    assert "Friday deploys are risky" in t.steps[0]["reasoning"]
    assert t.final_text == "I'd wait until Monday."
    assert t.final_uid == "uid-ow-1"
    assert t.inbound_text == "Sam: should we deploy on Friday?"


def test_prior_turn_reasoning_is_excluded():
    t = build_trace(fx.OPEN_WEIGHT, model="qwen3")
    dumped = json.dumps(t.steps)
    assert "OLD REASONING" not in dumped


def test_inline_think_block():
    t = build_trace(fx.INLINE_THINK, assistant_response="4", model="deepseek-r1")
    assert t.steps[0]["reasoning"] == "Simple arithmetic."
    assert t.steps[0]["text"] == "4"
    assert t.reasoning_kind == "full"


def test_claude_summary():
    t = build_trace(fx.CLAUDE_SUMMARY, assistant_response="Here's the summary: we agreed to ship Monday.",
                    model="claude-opus-5-5")
    assert t.reasoning_kind == "summary"
    assert "Monday ship date" in t.steps[0]["reasoning"]


def test_summary_detected_from_carrier_even_with_unknown_model_name():
    t = build_trace(fx.CLAUDE_SUMMARY, model="my-proxy-model")
    assert t.reasoning_kind == "summary"


def test_tool_turn_keeps_reasoning_from_tool_step():
    t = build_trace(fx.TOOL_TURN, user_message="Is the staging server up?",
                    assistant_response="Yes, staging is up.", model="claude-sonnet-5-5")
    assert len(t.steps) == 2
    first, final = t.steps
    assert first["reasoning"] == "I should check staging health before answering."
    assert first["tool_calls"][0]["name"] == "terminal"
    assert "staging.example/health" in first["tool_calls"][0]["args"]
    assert first["tool_calls"][0]["result_preview"].startswith('{"status": "ok"')
    assert "id" not in first["tool_calls"][0]
    assert final["reasoning"] == ""
    assert final["text"] == "Yes, staging is up."
    assert t.final_uid == "uid-tool-final"
    assert t.reasoning_kind == "summary"


def test_tool_args_and_results_are_capped():
    big = "x" * 5000
    hist = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "reasoning": "r",
         "tool_calls": [{"id": "c", "function": {"name": "t", "arguments": big}}]},
        {"role": "tool", "tool_call_id": "c", "content": big},
        {"role": "assistant", "content": "done"},
    ]
    t = build_trace(hist)
    call = t.steps[0]["tool_calls"][0]
    assert len(call["args"]) == ARGS_CAP
    assert len(call["result_preview"]) == TOOL_RESULT_CAP


def test_reasoning_details_summary_skips_encrypted():
    t = build_trace(fx.REASONING_DETAILS, model="openrouter/some-model")
    assert t.steps[0]["reasoning"] == "Greeting; respond briefly."
    assert t.reasoning_kind == "summary"


def test_no_reasoning():
    t = build_trace(fx.NO_REASONING, assistant_response="pong", model="llama-3")
    assert t.reasoning_kind == "none"
    assert t.final_text == "pong"


def test_redaction_applied_to_args_results_and_inbound():
    hist = [
        {"role": "user", "content": "my key is SECRET123"},
        {"role": "assistant", "content": "", "reasoning": "r",
         "tool_calls": [{"id": "c", "function": {"name": "t", "arguments": '{"k": "SECRET123"}'}}]},
        {"role": "tool", "tool_call_id": "c", "content": "SECRET123"},
        {"role": "assistant", "content": "ok"},
    ]
    t = build_trace(hist, redact=lambda s: s.replace("SECRET123", "«redacted»"))
    dumped = json.dumps(t.steps) + t.inbound_text
    assert "SECRET123" not in dumped
    assert "«redacted»" in dumped


def test_turn_start_skips_midturn_user_nudge():
    hist = fx.PRIOR + [
        {"role": "user", "content": "real question"},
        {"role": "assistant", "content": "", "reasoning": "first thought",
         "tool_calls": [{"id": "c", "function": {"name": "t", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c", "content": "r"},
        {"role": "user", "content": "[system nudge] please continue"},
        {"role": "assistant", "content": "answer", "reasoning": "second thought"},
    ]
    assert find_turn_start(hist, "real question") == len(fx.PRIOR)
    t = build_trace(hist, user_message="real question")
    assert [s["reasoning"] for s in t.steps] == ["first thought", "second thought"]
    # Without the user message, fall back to the last user row (Hermes's own boundary).
    assert find_turn_start(hist) == len(hist) - 2


def test_content_parts_list():
    hist = [{"role": "user", "content": [{"type": "text", "text": "hello"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "hi"}], "reasoning": "r"}]
    t = build_trace(hist)
    assert t.inbound_text == "hello"
    assert t.final_text == "hi"


def test_empty_history():
    t = build_trace([], assistant_response="x")
    assert t.steps == [] and t.final_text == "x" and t.reasoning_kind == "none"


def test_silence_markers():
    assert is_silence("[SILENT]")
    assert is_silence("  NO_REPLY ")
    assert not is_silence("I'll stay SILENT on that.")
    assert not is_silence("")
    assert not is_silence(None)
    assert is_silence("\u200b")          # seen live: Claude replied with a lone zero-width space
    assert is_silence(" \u200b\ufeff ")
    assert not is_silence("\u200bhi")


def test_summary_model_names():
    assert is_summary_model("claude-opus-5-5")
    assert is_summary_model("anthropic/claude-sonnet-4.6")
    assert is_summary_model("gpt-5.2-codex")
    assert is_summary_model("openai/o3")
    assert not is_summary_model("qwen/qwen3-235b-a22b")
    assert not is_summary_model("deepseek-v4")
    assert not is_summary_model("")
