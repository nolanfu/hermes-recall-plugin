from reasoning_recall.store import TURN_COLUMNS, open_store


def row(turn_id, created_at, chat="c1", **kw):
    base = {c: None for c in TURN_COLUMNS}
    base.update(turn_id=turn_id, platform="telegram", chat_id=chat, created_at=created_at,
                final_text=f"reply {turn_id}", status="pending", trace_json=[])
    base.update(kw)
    return base


def test_schema_and_roundtrip(store):
    store.insert_turn(row("a", 1.0, trace_json=[{"reasoning": "why"}]))
    got = store.get_turn("a")
    assert got["trace_json"] == '[{"reasoning": "why"}]'
    tables = {r[0] for r in store.conn.execute("select name from sqlite_master where type='table'")}
    assert {"turns", "sent_messages"} <= tables


def test_recent_turns_scoped_to_chat(store):
    store.insert_turn(row("a", 1.0, chat="c1"))
    store.insert_turn(row("b", 2.0, chat="c2"))
    store.insert_turn(row("c", 3.0, chat="c1"))
    assert [r["turn_id"] for r in store.recent_turns("telegram", "c1")] == ["c", "a"]
    assert [r["turn_id"] for r in store.recent_turns("telegram", "c2")] == ["b"]
    assert store.recent_turns("discord", "c1") == []


def test_fts_indexes_reply_and_inbound_text(store):
    if not store.fts:
        return
    store.insert_turn(row("a", 1.0, final_text="ship it monday", inbound_text="when do we deploy"))
    store.insert_turn(row("b", 2.0, final_text="[SILENT]", inbound_text="Sam asked about the database"))
    hit = lambda q: [r[0] for r in store.conn.execute(
        "select t.turn_id from turns_fts f join turns t on t.rowid = f.rowid where turns_fts match ?", (q,))]
    assert hit("monday") == ["a"]
    assert hit("database") == ["b"]
    store.conn.execute("update turns set final_text = 'tuesday' where turn_id = 'a'")
    assert hit("monday") == [] and hit("tuesday") == ["a"]


def test_prune(store):
    day = 86400
    now = 100 * day
    store.insert_turn(row("old", now - 91 * day))
    store.insert_turn(row("new", now - 1 * day))
    store.conn.execute("insert into sent_messages values ('telegram','c1','m1','old',0)")
    store.conn.commit()
    assert store.prune(90, now=now) == 1
    assert store.get_turn("old") is None and store.get_turn("new") is not None
    assert store.conn.execute("select count(*) from sent_messages").fetchone()[0] == 0
    assert store.prune(0, now=now) == 0


def test_reopen_is_idempotent(tmp_path):
    p = tmp_path / "x.db"
    s1 = open_store(p)
    s1.insert_turn(row("a", 1.0))
    s1.conn.close()
    s2 = open_store(p)
    assert s2.get_turn("a") is not None
