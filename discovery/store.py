"""Small offline reference. The caller validates completeness before reconciliation."""
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlsplit

SCHEMA = """
CREATE TABLE IF NOT EXISTS employers(
 domain TEXT PRIMARY KEY, name TEXT NOT NULL, industry TEXT, careers TEXT, geography TEXT);
CREATE TABLE IF NOT EXISTS boards(
 board TEXT PRIMARY KEY, domain TEXT NOT NULL REFERENCES employers(domain));
CREATE TABLE IF NOT EXISTS jobs(
 board TEXT NOT NULL REFERENCES boards(board), external_id TEXT NOT NULL,
 title TEXT NOT NULL, url TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
 misses INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'active',
 PRIMARY KEY(board,external_id));
CREATE TABLE IF NOT EXISTS observations(
 board TEXT NOT NULL REFERENCES boards(board), run_id TEXT NOT NULL,
 observed TEXT NOT NULL, outcome TEXT NOT NULL, PRIMARY KEY(board,run_id));
"""


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    return db


def register(db, domain, name, industry, careers, geography, board):
    with db:
        db.execute("INSERT OR IGNORE INTO employers VALUES (?,?,?,?,?)",
                   (domain, name, industry, careers, geography))
        db.execute("INSERT OR IGNORE INTO boards VALUES (?,?)", (board, domain))
        owner = db.execute("SELECT domain FROM boards WHERE board=?", (board,)).fetchone()
        if owner["domain"] != domain:
            raise ValueError("board ownership conflict")


def observe(db, board, run_id, rows, *, complete):
    """One logical run per board. Input rows are normalized (id, title, URL) tuples."""
    stamp = datetime.now(timezone.utc).isoformat()
    with db:
        recorded = db.execute("INSERT OR IGNORE INTO observations VALUES (?,?,?,?)",
                              (board, run_id, stamp, "held"))
        if not recorded.rowcount:
            return "replay"
        if complete is not True or not rows:
            return "held"
        seen = set()
        for key, title, url in rows:
            if not key.strip() or not title.strip() or key in seen:
                raise ValueError("invalid or repeated posting")
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname:
                raise ValueError("invalid URL")
            seen.add(key)
            db.execute("""INSERT INTO jobs(board,external_id,title,url,first_seen,last_seen)
                          VALUES (?,?,?,?,?,?) ON CONFLICT(board,external_id) DO UPDATE SET
                          title=excluded.title,url=excluded.url,last_seen=excluded.last_seen,
                          misses=0,state='active'""", (board, key, title, url, stamp, stamp))
        for row in db.execute("SELECT external_id FROM jobs WHERE board=?", (board,)).fetchall():
            if row["external_id"] not in seen:
                db.execute("""UPDATE jobs SET misses=misses+1,
                            state=CASE WHEN misses>=1 THEN 'presumed_closed' ELSE 'missing' END
                            WHERE board=? AND external_id=?""", (board, row["external_id"]))
        db.execute("UPDATE observations SET outcome='complete' WHERE board=? AND run_id=?",
                   (board, run_id))
        return "complete"
