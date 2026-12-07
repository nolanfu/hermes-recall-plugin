# reasoning_recall (Hermes plugin)

Lets a Hermes agent recall *why* it sent a past message. Built against Hermes Agent **v0.23.6**.

Design: see the plan doc "Plan: Reasoning recall for Hermes Agent". This repo is the plugin;
a small core patch (the `final_delivered` event) lives on the `nolanfu/hermes-agent` fork.

## Status

| Step | What | State |
|---|---|---|
| 1 | Record each turn's reasoning (`post_llm_call`) | **done** |
| 2 | `recall_reasoning` tool with `last_n` / `query` / `message_id` | **done** |
| 3 | Link Telegram message IDs (needs the `final_delivered` core patch on the fork) | **done** |
| 4 | Reply-to hint (`pre_gateway_dispatch`) | **done** |
| 5 | Optional `<rationale>` block (`transform_llm_output`) | **done** |
| 6 | Private notes: `<note>` blocks, put back into history (`llm_request` middleware), `hermes notes` | **done** |
| 7 | `/why` command (no model call); recorded thinking never goes back to the model | **done** |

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

## The `recall_reasoning` tool

Always scoped to the current platform and chat: a valid ID from another chat returns nothing.

What the tool returns goes back to the model, so it carries only what the agent wrote as output:
the reply, the message it answered, its `<rationale>`, its private notes, and the tools it called.
**The recorded thinking is never returned.** Feeding a model its own past thinking and asking it
to repeat it ("share the reasoning word for word", as the old SOUL line said) gets the request
refused by Anthropic's API: "This request was blocked as it seems to violate Anthropic's Terms of
Service restrictions on reverse engineering or duplicating model outputs." The thinking stays in the
database for `/why` and `hermes notes`, which make no model call.

| Argument | Behavior |
|---|---|
| `message_id` | The turn behind one of the agent's replies (any chunk, once step 3 links IDs), or the turn for a message it was answering or chose not to answer |
| `last_n` (1-10) | The agent's last N turns in this chat, newest first. Default 1 |
| `query` | Full-text search over reply text, rationale, private notes and the inbound message |
| `include_silent` | With `last_n` / `query`, also return silent turns |
| `detail` | `brief` (default: tool names only) or `full` (every step's tool calls with args and result previews, and interim text; 6,000-char cap) |

## `/why`: read the record in the chat

`/why` reads the database and replies with plain text. **No model sees the request or the reply.**

| Send | Shows |
|---|---|
| `/why` | The agent's latest turn in this chat |
| `/why` as a reply to a bot message (or to a message it skipped) | That message's turn |
| `/why 5002` | The turn behind Telegram message 5002 |
| `/why deploy friday` | The latest turn whose reply, notes, rationale or inbound message match |

Each answer gives the message the agent was answering, its reply, its notes, its rationale, and the
recorded thinking (capped at 1,000 characters). It posts in the chat where it was typed, so in a
group everyone there sees the notes. To limit who can run it, use Hermes's slash-command gate in the
platform's `extra:` block (`allow_admin_from`, plus `user_allowed_commands` for everyone else; see
Hermes's slash-command docs). With no gate, anyone the bot answers can run it.

Hermes's Tool Search defers plugin tools by default, so the model first finds
`recall_reasoning` through `tool_search` (two extra calls per lookup). Set
`tools.tool_search.enabled: off` to keep every tool loaded if that gets in the way.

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
        hold_stream: true       # only the final, stripped reply is sent (see "Private notes")
```

Check what was recorded:

```bash
sqlite3 ~/.hermes/plugin-data/reasoning_recall/reasoning_recall.db \
  'select status, reasoning_kind, length(trace_json), substr(final_text,1,60) from turns order by created_at desc limit 10'
```

## Deploying to the droplet

One command from your PC, in this repo, after merging to `main`. First tell it where Hermes runs,
once: put your ssh destination (`user@host` or a `~/.ssh/config` alias) in `.deploy-target` in the
repo root. That file is gitignored. `HERMES_DEPLOY_TARGET` overrides it.

```bash
echo 'user@your-hermes-host' > .deploy-target
```

Then:

```bash
scripts/deploy              # deploy origin/main
scripts/deploy --status     # what's deployed, recent deploys, gateway state
scripts/deploy --rollback   # undo the last deploy
scripts/deploy origin/foo   # deploy a branch, tag or commit instead
```

**On Windows**, use `scripts\deploy.cmd` with the same arguments (`scripts\deploy.cmd --status`,
`scripts\deploy.cmd --setup`, and so on). It runs `scripts/deploy.ps1` through PowerShell and needs
only the OpenSSH client that ships with Windows 10/11. `.deploy-target` works the same way; in
PowerShell, create it with `Set-Content .deploy-target 'user@your-hermes-host'`.

It SSHes to that host and runs `scripts/deploy-remote.sh` in the plugin's clone there: fetch, check out the target, run
`hermes plugins doctor --ci`, restart `hermes-gateway`, and check it stays up. If doctor fails it
puts the old commit back without restarting; if the gateway doesn't come back it rolls back and
restarts again. Deploys are logged in `.git/deploy-history` on the droplet. After a good deploy
(or rollback) it runs `hermes sessions refresh-prompts`, so every chat rebuilds its system prompt
from the current SOUL.md, skills and plugins on its next message, history kept: no `/new` needed.
Edit the SOUL before deploying and the same refresh picks it up. One limit: a chat keeps its pinned
tool list, so a new tool is added but a changed description of an existing tool may only reach
chats started after the deploy (or after `/new`).

**One-time setup** (makes the droplet's plugin folder a git clone with a read-only deploy key):

```bash
scripts/deploy --setup
```

The first run prints a public key: add it at
<https://github.com/nolanfu/hermes-recall-plugin/settings/keys/new> with write access off, then run
it again. It moves the old plain copy to `~/.hermes/plugin-backups/` and restarts
nothing.

## Releasing and deploying from GitHub (no terminal)

The **Release and deploy** workflow (`.github/workflows/release-deploy.yml`) does the deploy above
from GitHub, so it can be run from the Actions tab, the GitHub mobile app, or by Claude through the
API. It only runs when started by hand. Actions:

| Action | What it does |
|---|---|
| `release` | Tags a commit on main (default: tip of main) as `release-YYYY-MM-DD.N` (Pacific date, N counts up from 1), pushes the tag, deploys it |
| `deploy-tag` | Deploys an existing release tag: redeploy, or go back to an earlier release |
| `rollback` | Undoes the last deploy on the droplet |
| `status` | What's deployed, recent deploys, gateway state |

A release tag is pushed before its deploy, so a failed deploy leaves its tag behind; the next
release just takes the next number. The run's summary shows the end of the droplet's output.

**How it's locked down.** The workflow SSHes in with its own key, separate from the droplet's
read-only GitHub deploy key. On the droplet, `~/.ssh/authorized_keys` lets that key do nothing but
run `~/.local/bin/reasoning-recall-deploy-gate` (`restrict`: no shell, no port forwarding, no
terminal). The gate accepts only `status`, `rollback` and `deploy <release tag>`, and only deploys a
tag whose commit is on origin/main. It is a copy of `scripts/deploy-gate.sh` installed outside the
plugin's clone, so a merged PR can't widen what the key may do. The droplet's host key is pinned in a
secret, so the workflow won't talk to any other host.

**One-time setup** (after `scripts/deploy --setup` has been done). Paste this on the droplet, as the
user Hermes runs as (DigitalOcean's web console works):

```bash
cd ~/.hermes/plugins/reasoning_recall && git fetch -q origin && git show origin/main:scripts/setup-actions-deploy.sh | bash
```

It installs the gate, makes the key, authorizes it for the gate only, and prints three values. Add
each as a secret at <https://github.com/nolanfu/hermes-recall-plugin/settings/secrets/actions>:
`DEPLOY_TARGET` (`user@host`; a `~/.ssh/config` alias won't work on GitHub's runners),
`DEPLOY_HOST_KEY` and `DEPLOY_SSH_KEY`. The private key isn't kept on the droplet. Run the setup
again to rotate the key or to install a newer gate (the old key stops working). SSH must be reachable
from GitHub's runners on port 22.

## Optional `<rationale>` block

Claude's thinking summaries are often one sentence or missing. Add the "Optional: rationale"
section of `docs/SOUL-snippet.md` to the agent's SOUL and the model ends each reply with
`<rationale>…</rationale>`. The plugin strips it before the reply is stored or sent and saves it
with the turn (`rationale`, searchable, returned by `recall_reasoning`). The strip is always on,
so the block never leaks even if the SOUL line is removed later. The transform registers with
`hold_stream`, so while the plugin is loaded Hermes sends only the final, stripped reply: no token
streaming, and no interim "commentary" messages the model writes between tool calls (the
transform never sees those, so a note in them would leak). Set `hold_stream: false` in the plugin
settings to get those back at that risk.

## Private notes

Add the "Private notes" section of `docs/SOUL-snippet.md` to the SOUL. The model can then write
`<note>…</note>` anywhere in a reply: things to remember about the chat or the people in it.

- **Strip and store.** The same `transform_llm_output` hook removes the notes before the reply is
  stored or sent (a reply that was only notes becomes `[SILENT]`). The recorder saves them in the
  `notes` table with the turn, along with `reply_hash`, a hash of the reply exactly as Hermes stored
  it. Caps: 1,000 characters per note and 3 notes per reply, cut with a visible marker. An unclosed
  `<note>` is left in the text as is.
- **Put back.** An `llm_request` middleware runs on every provider request. It hashes each past
  assistant reply in the outgoing history, finds the stored turn with the same hash in this
  conversation (scoped by session key, so per chat, or per person with `group_sessions_per_user`),
  and appends its notes to that message as
  `<private_note written_at="2026-12-07 14:02 UTC">…</private_note>`. Identical replies ("ok") are
  matched from the newest end. The current turn's messages are never touched, and the output is
  deterministic, so the prompt cache prefix stays the same from one request to the next. Request
  shapes: Anthropic Messages, OpenAI Chat Completions, Codex Responses; anything else passes through.
- **Compaction.** Once a turn is summarized away, its notes stop coming back in history, but they stay
  searchable through `recall_reasoning` (`private_notes` in results, and `query` covers them).
- **Reading them.** `hermes notes` lists chats with notes; `hermes notes <chat_id>` prints a chat's
  notes with the message each one answered (`--json`, `--limit N`, `--db PATH`). Pruned with turns
  (`retention_days`, default 90).

## Notes

- **Set `agent.reasoning_effort` or nothing gets recorded on Claude.** Hermes's default is
  empty, and then it sends no thinking parameter to Anthropic, so Claude doesn't think at all
  (seen live on v0.23.6: 5 of 5 gateway turns had no reasoning). Set e.g.
  `agent.reasoning_effort: medium`. Even then Claude thinks adaptively and often skips easy
  turns and tool-call steps; those record `reasoning_kind = none`. The `<rationale>` option
  (step 5) covers that.
- A reply that is only invisible characters (Claude sometimes sends a lone zero-width space
  instead of `[SILENT]`) is recorded as `silent`.
- The hook reads the chat from Hermes's session context, so the plugin must run
  in-process (the default `plugins.isolation`), not in the plugin host.

## Tests

No Hermes install needed:

```bash
python -m pytest -c tests/pytest.ini tests
```
