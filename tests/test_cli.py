import argparse
import io
import json

from reasoning_recall import cli


def _args(*argv):
    p = argparse.ArgumentParser()
    cli.setup_parser(p)
    return p.parse_args(list(argv))


def _seed(store):
    store.insert_turn({"turn_id": "a", "platform": "telegram", "chat_id": "-5", "created_at": 100.0,
                       "actor_name": "Sam", "inbound_text": "can you send the checklist?",
                       "final_text": "Yes, by Monday.", "status": "pending"},
                      [{"turn_id": "a", "idx": 0, "platform": "telegram", "chat_id": "-5",
                        "text": "Promised Sam a checklist by Monday.", "created_at": 100.0},
                       {"turn_id": "a", "idx": 1, "platform": "telegram", "chat_id": "-5",
                        "text": "Sam seemed stressed.", "created_at": 100.0}])
    store.insert_turn({"turn_id": "b", "platform": "telegram", "chat_id": "-7", "created_at": 200.0,
                       "final_text": "[SILENT]", "status": "silent"},
                      [{"turn_id": "b", "idx": 0, "platform": "telegram", "chat_id": "-7",
                        "text": "Stayed out of the banter.", "created_at": 200.0}])


def test_list_chats(store):
    _seed(store)
    out = io.StringIO()
    assert cli.run(_args(), store=store, out=out) == 0
    lines = out.getvalue().splitlines()
    assert lines[0].startswith("-7\t1 note(s)") and lines[1].startswith("-5\t2 note(s)")


def test_chat_notes_text(store):
    _seed(store)
    out = io.StringIO()
    cli.run(_args("-5"), store=store, out=out)
    text = out.getvalue()
    assert text.index("Promised Sam") < text.index("Sam seemed stressed")
    assert "replying to Sam: can you send the checklist?" in text and "reply: Yes, by Monday." in text


def test_chat_notes_json_and_silent(store):
    _seed(store)
    out = io.StringIO()
    cli.run(_args("-7", "--json"), store=store, out=out)
    rows = json.loads(out.getvalue())
    assert rows == [dict(rows[0], note="Stayed out of the banter.", silent=True)]


def test_empty(store):
    out = io.StringIO()
    cli.run(_args("-1"), store=store, out=out)
    assert "No notes" in out.getvalue()


def test_limit_keeps_newest(store):
    _seed(store)
    out = io.StringIO()
    cli.run(_args("-5", "--limit", "1", "--json"), store=store, out=out)
    assert [r["note"] for r in json.loads(out.getvalue())] == ["Sam seemed stressed."]


def test_main_requires_db(tmp_path, capsys):
    import pytest
    with pytest.raises(SystemExit):
        cli.main([])
    from reasoning_recall.store import open_store
    _seed(open_store(tmp_path / "x.db"))
    assert cli.main(["--db", str(tmp_path / "x.db"), "-5"]) == 0
    assert "Promised Sam" in capsys.readouterr().out
