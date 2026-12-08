"""SQLite journal for live takes and their browser scheduling receipts."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

JOURNAL_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS takes (
    id TEXT PRIMARY KEY, started TEXT NOT NULL, status TEXT NOT NULL,
    duration REAL NOT NULL DEFAULT 0, snapshot TEXT NOT NULL, capture TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS take_events (
    take_id TEXT NOT NULL REFERENCES takes(id), seq INTEGER NOT NULL, kind TEXT NOT NULL,
    at_s REAL NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(take_id, seq)
);
CREATE TABLE IF NOT EXISTS receipts (
    take_id TEXT NOT NULL, seq INTEGER NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(take_id, seq, kind),
    FOREIGN KEY(take_id, seq) REFERENCES take_events(take_id, seq)
);
CREATE TABLE IF NOT EXISTS motion_records (
    id TEXT PRIMARY KEY, capture TEXT UNIQUE, take_id TEXT UNIQUE REFERENCES takes(id),
    source_key TEXT UNIQUE, started TEXT NOT NULL, sport TEXT, wear TEXT NOT NULL,
    origin TEXT NOT NULL, stamp TEXT NOT NULL DEFAULT '', deleted INTEGER NOT NULL DEFAULT 0,
    include_in_baseline INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS motion_period ON motion_records(sport, started);
CREATE TABLE IF NOT EXISTS motion_summaries (
    record_id TEXT NOT NULL REFERENCES motion_records(id) ON DELETE CASCADE,
    version INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(record_id, version)
);
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Journal:
    def __init__(self, home):
        self.home = Path(home).resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = self.home / "studio.sqlite3"
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > JOURNAL_VERSION:
                raise ValueError("此作品库由更新的 Studio 创建。")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(motion_records)")}
            if "include_in_baseline" not in columns:
                db.execute("ALTER TABLE motion_records ADD COLUMN include_in_baseline INTEGER NOT NULL DEFAULT 1")
            db.execute(f"PRAGMA user_version={JOURNAL_VERSION}")
            db.execute("UPDATE takes SET status='recoverable' WHERE status='recording'")
            db.execute("PRAGMA trusted_schema=OFF")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                yield db
        finally:
            db.close()

    def start(self, take_id, started, snapshot, capture):
        with self.connect() as db:
            db.execute("INSERT INTO takes (id,started,status,snapshot,capture) VALUES (?,?,'recording',?,?)",
                       (take_id, started, encode(snapshot), capture))

    def append(self, take_id, events, duration):
        with self.connect() as db:
            db.executemany("INSERT INTO take_events VALUES (?,?,?,?,?)", [
                (take_id, event["seq"], event["kind"], event["at_s"], encode(event))
                for event in events
            ])
            db.execute("UPDATE takes SET duration=? WHERE id=?", (duration, take_id))

    def finish(self, take_id, status, duration, *, snapshot=None):
        with self.connect() as db:
            if snapshot is None:
                db.execute("UPDATE takes SET status=?,duration=? WHERE id=?", (status, duration, take_id))
            else:
                db.execute("UPDATE takes SET status=?,duration=?,snapshot=? WHERE id=?",
                           (status, duration, encode(snapshot), take_id))

    def acknowledge(self, take_id, receipts):
        with self.connect() as db:
            db.executemany("""INSERT OR IGNORE INTO receipts
                SELECT take_id, seq, ?, ? FROM take_events
                WHERE take_id=? AND seq=? AND kind='beat'""", [
                (receipt["kind"], encode(receipt), take_id, receipt["seq"]) for receipt in receipts
            ])

    def assess(self, take_id, values):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT snapshot,status FROM takes WHERE id=?", (take_id,)).fetchone()
            if row is None:
                raise LookupError("找不到现场演奏。")
            snapshot = json.loads(row["snapshot"])
            if row["status"] == "recording":
                raise ValueError("保存运动后可填写感受。")
            snapshot["assessment"] = values
            db.execute("UPDATE takes SET snapshot=? WHERE id=?", (encode(snapshot), take_id))

    def list_takes(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,started,status,duration,snapshot FROM takes ORDER BY started DESC")]

    def take(self, take_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM takes WHERE id=?", (take_id,)).fetchone()
            if row is None:
                raise LookupError("找不到现场演奏。")
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM take_events WHERE take_id=? ORDER BY seq", (take_id,))]
            receipts = [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM receipts WHERE take_id=? ORDER BY rowid", (take_id,))]
        return {**dict(row), "snapshot": json.loads(row["snapshot"]), "events": events, "receipts": receipts}
