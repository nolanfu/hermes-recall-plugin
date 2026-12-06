"""Canned ``conversation_history`` lists in the shapes Hermes v0.23.6 produces."""

PRIOR = [
    {"role": "system", "content": "You are a helpful group agent."},
    {"role": "user", "content": "earlier question"},
    {"role": "assistant", "content": "earlier answer", "reasoning": "OLD REASONING - must not leak"},
]

# Open-weight thinking model: full reasoning in `reasoning` + `reasoning_content`.
OPEN_WEIGHT = PRIOR + [
    {"role": "user", "content": "Sam: should we deploy on Friday?"},
    {"role": "assistant", "content": "I'd wait until Monday.",
     "reasoning": "Friday deploys are risky; nobody is on call over the weekend.",
     "reasoning_content": "Friday deploys are risky; nobody is on call over the weekend.",
     "finish_reason": "stop", "message_uid": "uid-ow-1"},
]

# Same model, but the <think> block survived in content (no structured field).
INLINE_THINK = PRIOR + [
    {"role": "user", "content": "what's 2+2?"},
    {"role": "assistant", "content": "<think>Simple arithmetic.</think>4", "finish_reason": "stop"},
]

# Claude via the native adapter: summarized thinking in `reasoning`, signed blocks alongside.
CLAUDE_SUMMARY = PRIOR + [
    {"role": "user", "content": "Pat: can you summarize the thread?"},
    {"role": "assistant", "content": "Here's the summary: we agreed to ship Monday.",
     "reasoning": "The user wants a recap. Key decision was the Monday ship date.",
     "anthropic_content_blocks": [{"type": "thinking", "thinking": "...", "signature": "sig"},
                                  {"type": "text", "text": "Here's the summary..."}],
     "finish_reason": "end_turn", "message_uid": "uid-claude-1"},
]

# Tool-using turn: the deciding reasoning is on the tool-call step, final reasoning is NULL.
TOOL_TURN = PRIOR + [
    {"role": "user", "content": "Is the staging server up?"},
    {"role": "assistant", "content": "", "reasoning": "I should check staging health before answering.",
     "tool_calls": [{"id": "call_1", "type": "function",
                     "function": {"name": "terminal",
                                  "arguments": '{"command": "curl -s https://staging.example/health"}'}}],
     "finish_reason": "tool_calls"},
    {"role": "tool", "tool_call_id": "call_1", "content": '{"status": "ok", "uptime": 12345}'},
    {"role": "assistant", "content": "Yes, staging is up.", "reasoning": None,
     "finish_reason": "stop", "message_uid": "uid-tool-final"},
]

# Agent chose not to answer.
SILENT_TURN = PRIOR + [
    {"role": "user", "content": "Sam: lol"},
    {"role": "assistant", "content": "[SILENT]",
     "reasoning": "This is banter between members and doesn't need a reply.",
     "finish_reason": "stop", "message_uid": "uid-silent"},
]

# OpenRouter-style reasoning_details only.
REASONING_DETAILS = PRIOR + [
    {"role": "user", "content": "hi"},
    {"role": "assistant", "content": "hello!", "reasoning": None,
     "reasoning_details": [{"type": "reasoning.encrypted", "data": "xxxx"},
                           {"type": "reasoning.summary", "summary": "Greeting; respond briefly."}],
     "finish_reason": "stop"},
]

# Non-reasoning model.
NO_REASONING = PRIOR + [
    {"role": "user", "content": "ping"},
    {"role": "assistant", "content": "pong", "finish_reason": "stop"},
]
