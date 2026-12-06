"""reasoning_recall: lets a Hermes agent recall why it sent a past message.

Records each turn's reasoning, tool calls and final text into
``<hermes home>/plugin-data/reasoning_recall/reasoning_recall.db`` and exposes the
``recall_reasoning`` tool, scoped to the current chat.

Settings (``plugins.entries.reasoning_recall.settings`` in config.yaml):
  platforms:       platforms to record (default: [telegram])
  retention_days:  delete turns older than this on startup (default: 90; 0 keeps everything)
"""

from __future__ import annotations

import logging

from . import schemas
from .hinter import Hinter
from .linker import Linker
from .rationale import RationaleStash, make_transform
from .recall import Recall
from .recorder import DEFAULT_PLATFORMS, Recorder
from .store import StoreRegistry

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

    stash = RationaleStash()
    # Always strip <rationale> blocks (harmless when the SOUL line is off); keep gateway streaming
    # off, since a streamed reply reaches the chat before this transform runs.
    ctx.register_hook("transform_llm_output", make_transform(stash))
    recorder = Recorder(store_getter=_registry.get, platforms=platforms, redact=redact,
                        rationale_stash=stash)
    ctx.register_hook("post_llm_call", recorder.on_post_llm_call)

    linker = Linker(store_getter=_registry.get, platforms=platforms)
    ctx.register_hook("gateway_platform_event", linker.on_platform_event)

    hinter = Hinter(store_getter=_registry.get, platforms=platforms)
    ctx.register_hook("pre_gateway_dispatch", hinter.on_pre_gateway_dispatch)

    recall = Recall(store_getter=_registry.get)
    ctx.register_tool(name="recall_reasoning", toolset="reasoning_recall",
                      schema=schemas.RECALL_REASONING, handler=recall.handle,
                      description="Recall the reasoning behind your past replies in this chat",
                      default_platforms=tuple(DEFAULT_PLATFORMS))

    try:
        days = ctx.get_config("retention_days", DEFAULT_RETENTION_DAYS)
        removed = _registry.get().prune(float(days if days is not None else DEFAULT_RETENTION_DAYS))
        if removed:
            logger.info("reasoning_recall: pruned %d old turns", removed)
    except Exception:
        logger.debug("reasoning_recall: startup prune skipped", exc_info=True)
