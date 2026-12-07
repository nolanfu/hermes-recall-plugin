"""``hermes notes``: read the agent's private notes from the plugin DB.

    hermes notes                  list chats that have notes, with counts
    hermes notes <chat_id>        a chat's notes, newest last
    hermes notes <chat_id> --json

Also runnable without Hermes's CLI, from the plugins directory:
``python -m reasoning_recall.cli --db <path> [chat_id]``.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path
from typing import Any, Optional

DEFAULT_LIMIT = 50
DESCRIPTION = ("List the private notes the agent wrote in a chat, oldest first, with the message each "
               "one answered. Without a chat ID, list the chats that have notes.")


def setup_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("chat", nargs="?", help="chat ID (e.g. -5123038009). Omit to list chats with notes.")
    parser.add_argument("--platform", default="telegram", help="platform (default: telegram)")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                        help=f"show at most this many of the newest notes (default: {DEFAULT_LIMIT})")
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    parser.add_argument("--db", help="path to reasoning_recall.db (default: the active profile's)")


def _when(ts: Any) -> str:
    return _dt.datetime.fromtimestamp(float(ts or 0)).astimezone().strftime("%Y-%m-%d %H:%M %Z")


def list_chats(conn, platform: str) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT chat_id, COUNT(*), MAX(created_at) FROM notes WHERE platform = ? "
        "GROUP BY chat_id ORDER BY MAX(created_at) DESC", (platform,))
    return [{"chat_id": r[0], "notes": r[1], "last_note_at": r[2]} for r in cur.fetchall()]


def chat_notes(conn, platform: str, chat_id: str, limit: int) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT n.created_at, n.idx, n.text, n.thread_id, t.actor_name, t.inbound_text, t.final_text, "
        "t.status FROM notes n JOIN turns t ON t.turn_id = n.turn_id "
        "WHERE n.platform = ? AND n.chat_id = ? ORDER BY n.created_at DESC, n.idx DESC LIMIT ?",
        (platform, chat_id, int(limit)))
    rows = [{"written_at": r[0], "index": r[1], "note": r[2], "thread_id": r[3], "replying_to_from": r[4],
             "replying_to": r[5], "reply": r[6], "silent": r[7] == "silent"} for r in cur.fetchall()]
    rows.reverse()
    return rows


def _short(text: Optional[str], n: int = 100) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def run(args: argparse.Namespace, store=None, out=None) -> int:
    out = out or sys.stdout
    if store is None:
        from .store import StoreRegistry
        store = StoreRegistry().get(Path(args.db) if getattr(args, "db", None) else None)
    with store.lock:
        if not args.chat:
            chats = list_chats(store.conn, args.platform)
            if args.json:
                print(json.dumps(chats, ensure_ascii=False, indent=2), file=out)
            elif not chats:
                print(f"No notes yet on {args.platform}.", file=out)
            else:
                for c in chats:
                    print(f"{c['chat_id']}\t{c['notes']} note(s)\tlast {_when(c['last_note_at'])}", file=out)
            return 0
        rows = chat_notes(store.conn, args.platform, str(args.chat), args.limit)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2), file=out)
        return 0
    if not rows:
        print(f"No notes in {args.platform} chat {args.chat}.", file=out)
        return 0
    for r in rows:
        head = f"[{_when(r['written_at'])}]"
        if r["replying_to_from"] or r["replying_to"]:
            head += f" replying to {r['replying_to_from'] or '?'}: {_short(r['replying_to'], 80)}"
        print(head, file=out)
        print("  note:  " + r["note"].replace("\n", "\n         "), file=out)
        print("  reply: " + ("(silent)" if r["silent"] else _short(r["reply"])), file=out)
        print(file=out)
    return 0


def handle(args: argparse.Namespace) -> int:
    """``set_defaults(func=...)`` target for ``hermes notes``."""
    return run(args)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="notes", description="Read the agent's private notes.")
    setup_parser(parser)
    args = parser.parse_args(argv)
    if not args.db:
        parser.error("--db is required outside Hermes")
    from .store import open_store
    return run(args, store=open_store(Path(args.db)))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
