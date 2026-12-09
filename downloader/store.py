import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import config

DEFAULTS = {"quality": "1080", "concurrency": 2, "engine": "auto"}


@contextmanager
def connection():
    db = sqlite3.connect(config.DB, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=15000")
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def init():
    config.prepare()
    with connection() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, url TEXT NOT NULL, platform TEXT NOT NULL,
            state TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',
            author TEXT NOT NULL DEFAULT '', video_id TEXT DEFAULT '',
            duration REAL, metadata TEXT NOT NULL DEFAULT '{}',
            quality TEXT NOT NULL, engine TEXT NOT NULL DEFAULT 'auto',
            progress REAL NOT NULL DEFAULT 0, downloaded INTEGER DEFAULT 0,
            total INTEGER DEFAULT 0, speed REAL DEFAULT 0, eta INTEGER,
            error_code TEXT DEFAULT '', message TEXT NOT NULL DEFAULT '',
            file_path TEXT DEFAULT '', file_size INTEGER DEFAULT 0,
            attempt INTEGER DEFAULT 0, retry_at REAL DEFAULT 0,
            auto_start INTEGER DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, created);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions (platform TEXT PRIMARY KEY, secret BLOB NOT NULL, updated REAL NOT NULL);
        """)
        for k, v in DEFAULTS.items():
            db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", (k, json.dumps(v)))


def decode(row):
    if row is None:
        return None
    d = dict(row)
    d["metadata"] = json.loads(d["metadata"])
    return d


def get(job_id):
    with connection() as db:
        return decode(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def completed_video(job):
    if not job or job["state"] != "completed" or not job["file_path"]:
        return None
    try:
        path = Path(job["file_path"]).resolve()
        downloads_root = config.DOWNLOADS.resolve()
        if path.is_relative_to(downloads_root) and path.is_file() and path.suffix.lower() == ".mp4":
            return path
    except OSError:
        return None
    return None


def jobs():
    with connection() as db:
        return [decode(r) for r in db.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 500")]


def update(job_id, **values):
    allowed = {"state", "title", "author", "video_id", "duration", "metadata", "quality", "engine",
               "progress", "downloaded", "total", "speed", "eta", "error_code", "message", "file_path",
               "file_size", "attempt", "retry_at", "auto_start"}
    if not set(values) <= allowed:
        raise ValueError("Invalid job field")
    if "metadata" in values:
        values["metadata"] = json.dumps(values["metadata"], ensure_ascii=False)
    values["updated"] = time.time()
    with connection() as db:
        db.execute("UPDATE jobs SET " + ",".join(f"{k}=?" for k in values) + " WHERE id=?",
                   (*values.values(), job_id))


def create(url, platform, quality, engine="auto", auto_start=False):
    now = time.time()
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT * FROM jobs WHERE url=? AND quality=? AND state NOT IN ('failed','canceled','completed','waiting_auth') LIMIT 1",
                         (url, quality)).fetchone()
        if old:
            return decode(old), False
        job_id = uuid.uuid4().hex
        db.execute("INSERT INTO jobs (id,url,platform,state,quality,engine,auto_start,created,updated,message) VALUES (?,?,?,'pending',?,?,?,?,?,?)",
                   (job_id, url, platform, quality, engine, int(auto_start), now, now, "Đang chờ phân tích"))
    return get(job_id), True


def claim():
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM jobs WHERE state IN ('pending','queued','retry_wait') AND retry_at<=? ORDER BY created LIMIT 1", (time.time(),)).fetchone()
        if row is None:
            return None
        mode = "inspect" if row["state"] == "pending" or not row["title"] else "download"
        db.execute("UPDATE jobs SET state=?,message=?,updated=? WHERE id=?",
                   ("inspecting" if mode == "inspect" else "downloading", "Đang phân tích" if mode == "inspect" else "Đang kết nối nguồn", time.time(), row["id"]))
        result = decode(row)
        result["mode"] = mode
        return result


def recover():
    with connection() as db:
        db.execute("UPDATE jobs SET state=CASE WHEN state='inspecting' THEN 'pending' ELSE 'queued' END, message='Khôi phục sau khi mở lại app',speed=0,updated=? WHERE state IN ('inspecting','downloading','processing')", (time.time(),))


def settings():
    with connection() as db:
        saved = {r["key"]: json.loads(r["value"]) for r in db.execute("SELECT * FROM settings")}
    return {**DEFAULTS, **saved}


def save_settings(values):
    with connection() as db:
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", [(k, json.dumps(v)) for k, v in values.items()])


def public(job):
    d = {k: v for k, v in job.items() if k not in {"file_path", "metadata"}}
    d["metadata"] = {k: v for k, v in job["metadata"].items() if k in {"formats", "engine_version", "engine_name", "resolution"}}
    d["has_file"] = bool(job["file_path"]) and job["state"] == "completed"
    return d
