"""Bounded, read-only sampling of DCAS Jobs NYC Postings."""
import http.client
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

HOST = "data.cityofnewyork.us"
SOURCE = f"https://{HOST}/d/kpav-sd4t"
MAX_BYTES = 4 * 1024 * 1024
FIELDS = {
    "agency": "agency", "business_title": "title", "work_location": "location",
    "job_description": "description", "minimum_qual_requirements": "requirements",
    "salary_range_from": "salary_from", "salary_range_to": "salary_to",
    "salary_frequency": "salary_frequency", "number_of_positions": "positions_reported",
    "career_level": "career_level", "full_time_part_time_indicator": "employment_indicator",
}


class SourceUnavailable(Exception):
    """Safe diagnostic for a failed or denied request."""


def _windows_get(url):
    # Schannel uses native Windows trust and chain building. Ignore curlrc, proxies,
    # redirects, and credentials; never disable certificate verification.
    curl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
    try:
        result = subprocess.run(
            [str(curl), "-q", "--silent", "--proto", "=https", "--noproxy", "*",
             "--max-time", "20", "--max-filesize", str(MAX_BYTES), "--max-redirs", "0",
             "--header", "Accept: application/json", "--user-agent", "CareerDiscovery/0.1",
             "--write-out", "\n%{http_code}", url],
            capture_output=True, timeout=22, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceUnavailable(f"Windows HTTPS client failed ({type(exc).__name__})") from exc
    if result.returncode:
        raise SourceUnavailable(f"Windows HTTPS client failed (curl exit {result.returncode})")
    body, _, status = result.stdout.rpartition(b"\n")
    if status != b"200":
        code = status.decode("ascii") if len(status) == 3 and status.isdigit() else "unknown"
        raise SourceUnavailable(f"NYC Open Data HTTP {code}")
    return body


def _python_get(path):
    try:
        with closing(http.client.HTTPSConnection(HOST, timeout=20)) as connection:
            connection.request("GET", path,
                               headers={"Accept": "application/json", "User-Agent": "CareerDiscovery/0.1"})
            with connection.getresponse() as response:
                if response.status != 200:
                    raise SourceUnavailable(f"NYC Open Data HTTP {response.status}")
                if response.headers.get_content_type() != "application/json":
                    raise SourceUnavailable("NYC Open Data did not return JSON")
                body = response.read(MAX_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise SourceUnavailable(f"NYC Open Data connection failed ({type(exc).__name__})") from exc
    return body


def fetch(limit, ids=None):
    where = "posting_type = 'External'"
    if ids is not None:
        if not ids or len(ids) > limit or any(not re.fullmatch(r"[0-9]{1,24}", key) for key in ids):
            raise ValueError("invalid NYC refresh IDs")
        where += " AND job_id in (" + ",".join(f"'{key}'" for key in ids) + ")"
    query = urlencode({
        "$where": where,
        "$limit": limit,
        "$order": "job_id DESC, :id ASC",
        "$select": ",".join(("job_id", "posting_type", *FIELDS)),
    })
    path = "/resource/kpav-sd4t.json?" + query
    body = _windows_get(f"https://{HOST}{path}") if os.name == "nt" else _python_get(path)
    if len(body) > MAX_BYTES:
        raise SourceUnavailable("NYC Open Data response exceeded size limit")
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise SourceUnavailable("NYC Open Data returned invalid JSON") from exc


def normalize(payload, limit):
    if not isinstance(payload, list) or not 0 < len(payload) <= limit:
        raise ValueError("unexpected or empty NYC sample")
    by_id = {}
    for row in payload:
        if not isinstance(row, dict) or row.get("posting_type") != "External":
            raise ValueError("invalid or non-external NYC posting")
        job_id = row.get("job_id")
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9]{1,24}", job_id):
            raise ValueError("invalid NYC job ID")
        record = {"job_id": job_id, "source": "nyc_open_data", "source_url": SOURCE}
        for field, name in FIELDS.items():
            value = row.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > 100_000):
                raise ValueError(f"invalid NYC field: {field}")
            record[name] = value.strip() or None if value is not None else None
        if not record["agency"] or not record["title"]:
            raise ValueError("NYC posting is missing agency or title")
        record["employment_type"] = {"F": "full-time", "P": "part-time"}.get(record["employment_indicator"])
        record["posting_type"] = "External"
        if job_id in by_id and by_id[job_id] != record:
            raise ValueError("conflicting records for one NYC job ID")
        by_id[job_id] = record
    return by_id


def run(database, output, limit, *, refresh_existing=False):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if output.suffix.lower() != ".jsonl" or output.resolve() == database.resolve():
        raise ValueError("use a separate .jsonl output file")
    if output.exists():
        raise ValueError("output already exists; choose a new file")
    ids = None
    if refresh_existing:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            ids = [row[0] for row in db.execute("SELECT job_id FROM nyc_vacancies ORDER BY job_id LIMIT ?", (limit + 1,))]
        if not ids or len(ids) > limit:
            raise ValueError("refresh-existing requires a nonempty inventory within the requested limit")
    payload = fetch(limit) if ids is None else fetch(limit, ids)
    records = normalize(payload, limit)
    if ids is not None and set(records) != set(ids):
        raise SourceUnavailable("NYC refresh did not return every existing ID; inventory left unchanged")
    observed = datetime.now(timezone.utc).isoformat()
    database.parent.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    exported = []
    try:
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS nyc_vacancies (
                job_id TEXT PRIMARY KEY, record TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL)""")
            new = 0
            for job_id, record in records.items():
                existing = db.execute("SELECT first_seen FROM nyc_vacancies WHERE job_id = ?", (job_id,)).fetchone()
                first_seen = existing[0] if existing else observed
                new += existing is None
                db.execute("""INSERT INTO nyc_vacancies VALUES (?, ?, ?, ?)
                           ON CONFLICT(job_id) DO UPDATE SET
                           record=excluded.record, last_seen=excluded.last_seen""",
                           (job_id, json.dumps(record, ensure_ascii=False), first_seen, observed))
                excerpt = {key: value for key, value in record.items() if key != "description"}
                exported.append(dict(excerpt, first_seen=first_seen, last_seen=observed,
                                     coverage="bounded_sample", reconciliation="unreconciled"))
            stored = db.execute("SELECT count(*) FROM nyc_vacancies").fetchone()[0]
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                             delete=False) as stream:
                temporary = stream.name
                for record in exported:
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        # Publish the completed file without ever replacing an existing export.
        os.link(temporary, output)
    finally:
        if temporary is not None:
            os.unlink(temporary)
    return {"received": len(payload), "unique": len(records), "new": new,
            "stored": stored, "agencies": len({row["agency"] for row in records.values()}),
            "exported": len(exported)}
