"""reasoning_recall: lets a Hermes agent recall why it sent a past message, and keep private notes.

Records each turn's reasoning, tool calls and final text into
``<hermes home>/plugin-data/reasoning_recall/reasoning_recall.db`` and exposes the
``recall_reasoning`` tool, scoped to the current chat (replies, rationale, notes and tool names,
never the recorded thinking). ``/why`` shows a turn's record in the chat with no model call. ``<note>`` blocks in a reply are stripped
before anyone sees it and put back next to that reply in every later request (``reinsert.py``).
``hermes notes`` lists them.

Settings (``plugins.entries.reasoning_recall.settings`` in config.yaml):
  platforms:       platforms to record (default: [telegram])
  retention_days:  delete turns older than this on startup (default: 90; 0 keeps everything)
  hold_stream:     deliver only the final, note-stripped reply: no token streaming and no interim
                   "commentary" messages between tool calls (default: true). Turning it off lets a
                   note in streamed or interim text reach the chat.
"""

from __future__ import annotations

import logging

from . import cli, schemas
from .hinter import Hinter
from .linker import Linker
from .notes import OutputStash, make_transform
from .recall import Recall
from .reinsert import Reinserter
from .recorder import DEFAULT_PLATFORMS, Recorder
from .store import StoreRegistry
from .why import ARGS_HINT, DESCRIPTION as WHY_DESCRIPTION, WhyCommand

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 90

_registry = StoreRegistry()


def register(ctx):
    def platforms():
        value = ctx.get_config("platforms", None)
        if isinstance(value, str):
            return [value]
        return value if isinstance(value, (list, tuple)) and value else DEFAULT_PLATFORMS

    def redact(text: str) -> str:
        try:
            return ctx.redact_text(text)
        except Exception:
            return text

    stash = OutputStash()
    # Strip <note> and <rationale> blocks before the reply is stored or sent. hold_stream makes
    # Hermes deliver only the rewritten final (no token streaming, no interim commentary), so a
    # note can't reach the chat before this transform runs.
    hold = ctx.get_config("hold_stream", True)
    ctx.register_hook("transform_llm_output", make_transform(stash),
                      hold_stream=hold is not False and str(hold).lower() not in ("false", "off", "0", "no"))
    recorder = Recorder(store_getter=_registry.get, platforms=platforms, redact=redact,
                        output_stash=stash)
    ctx.register_hook("post_llm_call", recorder.on_post_llm_call)

    reinserter = Reinserter(store_getter=_registry.get, platforms=platforms)
    ctx.register_middleware("llm_request", reinserter.on_llm_request)

    linker = Linker(store_getter=_registry.get, platforms=platforms)
    ctx.register_hook("gateway_platform_event", linker.on_platform_event)

    hinter = Hinter(store_getter=_registry.get, platforms=platforms)
    ctx.register_hook("pre_gateway_dispatch", hinter.on_pre_gateway_dispatch)

    recall = Recall(store_getter=_registry.get)
    ctx.register_tool(name="recall_reasoning", toolset="reasoning_recall",
                      schema=schemas.RECALL_REASONING, handler=recall.handle,
                      description="Recall the reasoning behind your past replies in this chat",
                      default_platforms=tuple(DEFAULT_PLATFORMS))

    # /why: read the record from the DB and reply directly, with no model call.
    why = WhyCommand(store_getter=_registry.get)
    try:
        ctx.register_command("why", why.handle, description=WHY_DESCRIPTION, args_hint=ARGS_HINT)
    except Exception:
        logger.debug("reasoning_recall: /why not registered", exc_info=True)

    try:
        ctx.register_cli_command("notes", help="List the agent's private notes for a chat",
                                 setup_fn=cli.setup_parser, handler_fn=cli.handle,
                                 description=cli.DESCRIPTION)
    except Exception:
        logger.debug("reasoning_recall: CLI command not registered", exc_info=True)

    try:
        days = ctx.get_config("retention_days", DEFAULT_RETENTION_DAYS)
        removed = _registry.get().prune(float(days if days is not None else DEFAULT_RETENTION_DAYS))
        if removed:
            logger.info("reasoning_recall: pruned %d old turns", removed)
    except Exception:
        logger.debug("reasoning_recall: startup prune skipped", exc_info=True)
