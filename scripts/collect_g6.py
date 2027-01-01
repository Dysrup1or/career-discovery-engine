"""Bounded live G6 collection; provider snapshots and request receipts stay local."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from unittest.mock import patch

from discovery import nyc, sector
from discovery.corpus import _encoded, write_frozen_bytes


def utc():
    return datetime.now(timezone.utc).isoformat()


def log_attempt(out, source, url_path, fetch, *args):
    started = time.perf_counter()
    status = "succeeded"
    try:
        return fetch(*args)
    except (nyc.SourceUnavailable, ValueError, TypeError, KeyError) as exc:
        status = str(exc)
        raise
    finally:
        with (out / "requests.jsonl").open("ab") as stream:
            stream.write(_encoded({"source": source, "route": url_path, "result": status,
                                   "elapsed_s": round(time.perf_counter() - started, 3)}) + b"\n")


def seed_poll_clock(old_database, state):
    if state.exists():
        return
    with closing(sqlite3.connect(old_database.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        rows = db.execute("SELECT source, requested FROM polls").fetchall()
    with closing(sqlite3.connect(state)) as db, db:
        db.execute("CREATE TABLE polls (source TEXT PRIMARY KEY, requested TEXT NOT NULL)")
        db.executemany("INSERT INTO polls VALUES (?, ?)", rows)


def run(out, old_database):
    out.mkdir(parents=True, exist_ok=True)
    database = out / "collection.sqlite3"
    seed_poll_clock(old_database, database)
    get_json = sector.get_json
    for source in ("lever", "jobicy", "nyc"):
        receipt = out / f"{source}-receipt.json"
        snapshot = out / f"{source}-snapshot.json"
        if receipt.exists():
            continue
        started = time.perf_counter()
        status = {"provider": source, "started_at": utc()}
        try:
            if source == "nyc":
                raw = log_attempt(out, "nyc", "/resource/kpav-sd4t.json", nyc.fetch, 100)
                write_frozen_bytes(snapshot, _encoded({"observed": utc(), "rows": raw}))
                records = nyc.normalize(raw, 100)
                status.update(state="captured", received=len(raw), unique=len(records), scope="bounded external NYC sample")
            else:
                def monitored(host, path, query):
                    return log_attempt(out, source, path, get_json, host, path, query)

                with patch.object(sector, "get_json", side_effect=monitored):
                    counts = sector.live(database, snapshot, source, 100)
                status.update(state="captured", **counts)
        except (nyc.SourceUnavailable, ValueError, TypeError, KeyError, sqlite3.Error, OSError) as exc:
            status.update(state="failed", error=str(exc))
        status["elapsed_s"] = round(time.perf_counter() - started, 3)
        write_frozen_bytes(receipt, _encoded(status))
        print(json.dumps(status, sort_keys=True), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--historical-poll-db", type=Path, required=True)
    args = parser.parse_args()
    run(args.out, args.historical_poll_db)
