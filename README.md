# reasoning_recall (Hermes plugin)

Lets a Hermes agent recall *why* it sent a past message. Built against Hermes Agent **v0.23.6**.

Design: see the plan doc "Plan: Reasoning recall for Hermes Agent". This repo is the plugin;
a small core patch (the `final_delivered` event) lives on the `nolanfu/hermes-agent` fork.

## Status

| Step | What | State |
|---|---|---|
| 1 | Record each turn's reasoning (`post_llm_call`) | **done** |
| 2 | `recall_reasoning` tool with `last_n` / `query` | todo |
| 3 | Link Telegram message IDs (needs core patch) | todo |
| 4 | Reply-to hint (`pre_gateway_dispatch`) | todo |
| 5 | Optional `<rationale>` block | todo |

## What step 1 records

After every successful turn on a recorded platform (default: Telegram), one row goes into
`<hermes home>/plugin-data/reasoning_recall/reasoning_recall.db` (profile-scoped):

- chat, thread, session key/id, the inbound message ID and text, the actor
- every assistant step of the turn, in order: reasoning, tool calls (args capped at 300
  chars) with a result preview (200 chars), and step text
- final reply text, model, and `reasoning_kind`: `full` (open-weight traces), `summary`
  (Claude / OpenAI summaries), or `none`
- `status`: `pending` (a reply was produced) or `silent` (the agent answered `[SILENT]`)

Tool args, tool results, inbound text and the reply go through Hermes's redactor
(`ctx.redact_text`). Reasoning is already redacted by Hermes before the hook sees it.

## Install (dev)

```bash
git clone https://github.com/nolanfu/hermes-recall-plugin ~/.hermes/plugins/reasoning_recall
hermes plugins enable reasoning_recall
hermes plugins doctor ~/.hermes/plugins/reasoning_recall
```

Optional settings in `config.yaml`:

```yaml
plugins:
  entries:
    reasoning_recall:
      settings:
        platforms: [telegram]   # platforms to record
        retention_days: 90      # prune older turns at startup; 0 keeps everything
```

Check what was recorded:

```bash
sqlite3 ~/.hermes/plugin-data/reasoning_recall/reasoning_recall.db \
  'select status, reasoning_kind, length(trace_json), substr(final_text,1,60) from turns order by created_at desc limit 10'
```

## Notes

- **Claude thinks adaptively.** With Claude 4.6+ Hermes requests adaptive thinking, so the
  model often skips thinking on easy turns and on tool-call steps. Those turns record
  `reasoning_kind = none`. Raise `agent.reasoning_effort`, or use the `<rationale>` option
  (step 5), if too many turns come back empty.
- The hook reads the chat from Hermes's session context, so the plugin must run
  in-process (the default `plugins.isolation`), not in the plugin host.

## Tests

No Hermes install needed:

```bash
python -m pytest -c tests/pytest.ini tests
```
