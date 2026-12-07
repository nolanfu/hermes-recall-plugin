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


def test_migrates_schema_1_db(tmp_path):
    """A DB from plugin 0.1 (schema 1) gains reply_hash/notes_text, the notes table, and an FTS
    index that covers notes, with existing rows still searchable."""
    import sqlite3
    from reasoning_recall import store as st
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    v1 = (st._SCHEMA.replace(",\n  reply_hash     TEXT,\n  notes_text     TEXT\n);", "\n);", 1)
          .split("CREATE TABLE IF NOT EXISTS notes")[0])
    conn.executescript(v1)
    conn.executescript("""
CREATE VIRTUAL TABLE turns_fts USING fts5(final_text, rationale, inbound_text, content='turns', content_rowid='rowid');
CREATE TRIGGER turns_ai AFTER INSERT ON turns BEGIN
  INSERT INTO turns_fts(rowid, final_text, rationale, inbound_text) VALUES (new.rowid, new.final_text, new.rationale, new.inbound_text);
END;
""")
    assert "notes_text" not in {r[1] for r in conn.execute("PRAGMA table_info(turns)")}
    conn.execute("INSERT INTO turns (turn_id, platform, chat_id, created_at, final_text, status) "
                 "VALUES ('old', 'telegram', '-1', 1.0, 'legacy reply about bananas', 'pending')")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()

    s = st.open_store(path)
    cols = {r[1] for r in s.conn.execute("PRAGMA table_info(turns)")}
    assert {"reply_hash", "notes_text"} <= cols
    assert s.conn.execute("PRAGMA user_version").fetchone()[0] == st.SCHEMA_VERSION
    hits = s.conn.execute("SELECT rowid FROM turns_fts WHERE turns_fts MATCH 'bananas'").fetchall()
    assert len(hits) == 1
    s.insert_turn({"turn_id": "new", "platform": "telegram", "chat_id": "-1", "created_at": 2.0,
                   "final_text": "hi", "notes_text": "remember the mangoes", "status": "pending"},
                  [{"turn_id": "new", "idx": 0, "text": "remember the mangoes", "created_at": 2.0}])
    assert s.conn.execute("SELECT count(*) FROM turns_fts WHERE turns_fts MATCH 'mangoes'").fetchone()[0] == 1
    # Reopening a migrated DB is a no-op.
    s.conn.close()
    s2 = st.open_store(path)
    assert s2.conn.execute("SELECT count(*) FROM turns_fts WHERE turns_fts MATCH 'mangoes OR bananas'").fetchone()[0] == 2


def test_prune_removes_notes(store):
    store.insert_turn({"turn_id": "a", "platform": "telegram", "chat_id": "-1", "created_at": 1.0,
                       "status": "pending"},
                      [{"turn_id": "a", "idx": 0, "text": "n", "created_at": 1.0}])
    assert store.prune(1, now=10 * 86400) == 1
    assert store.conn.execute("SELECT count(*) FROM notes").fetchone()[0] == 0
