"""Read-only private-sector provider pilot and durable snapshot replay."""
import hashlib
import http.client
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from time import sleep
from urllib.parse import urlencode, urlsplit

from discovery.greenhouse import _Text
from discovery.nyc import MAX_BYTES, SourceUnavailable, _windows_get

INDUSTRIES = "business,supporting,management,project-management,seller,marketing"
NORMALIZATION_VERSION = "2"
HOSTS = {"jobicy.com", "api.lever.co", "api.eu.lever.co"}
# Official employer pages link to these exact imported board slugs.
BOARDS = {
    "contentsquare": ("Contentsquare", "https://contentsquare.com/careers/"),
    "kpler": ("Kpler", "https://www.kpler.com/company/careers"),
    "workwave": ("WorkWave", "https://www.workwave.com/careers"),
    "nitra": ("Nitra", "https://nitra.com/careers"),
    "floqast": ("FloQast", "https://www.floqast.com/careers"),
}


def get_json(host, path, query):
    if host not in HOSTS or not path.startswith("/") or path.startswith("//"):
        raise ValueError("unexpected provider endpoint")
    target = path + "?" + urlencode(query)
    if os.name == "nt":
        try:
            body = _windows_get(f"https://{host}{target}")
        except SourceUnavailable as exc:
            raise SourceUnavailable(str(exc).replace("NYC Open Data", host)) from exc
    else:
        try:
            with closing(http.client.HTTPSConnection(host, timeout=20)) as connection:
                connection.request("GET", target, headers={"Accept": "application/json"})
                with connection.getresponse() as response:
                    if response.status != 200:
                        raise SourceUnavailable(f"{host} HTTP {response.status}")
                    body = response.read(MAX_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise SourceUnavailable(f"{host} connection failed ({type(exc).__name__})") from exc
    if len(body) > MAX_BYTES:
        raise SourceUnavailable("provider payload exceeds size limit")
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise SourceUnavailable("provider did not return valid JSON") from exc


def _text(value):
    parser = _Text()
    parser.feed(value or "")
    parser.close()
    return " ".join("".join(parser.parts).split())


def _url(value, hosts, prefix):
    if not isinstance(value, str) or re.search(r"[\x00-\x20\\]", value):
        raise ValueError("invalid provider listing URL")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.netloc.lower() not in hosts or not parsed.path.startswith(prefix):
        raise ValueError("unexpected provider listing URL")
    return value


def _record(source, key, agency, title, url, **extra):
    if not isinstance(key, (str, int)) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", str(key)):
        raise ValueError("invalid provider ID")
    if not all(isinstance(item, str) and item.strip() for item in (agency, title)):
        raise ValueError("provider record missing title or employer")
    return {"source": source, "job_id": str(key), "agency": agency.strip(), "title": title.strip(),
            "source_url": url, "posting_type": "External", **extra}


def _salary(low, high, currency, period):
    return {"salary_from": str(low) if type(low) in (int, float, str) else None,
            "salary_to": str(high) if type(high) in (int, float, str) else None,
            "salary_currency": currency,
            "salary_frequency": {"year": "Annual", "yearly": "Annual", "annual": "Annual",
                                 "per-year-salary": "Annual", "hourly": "Hourly", "hour": "Hourly",
                                 "per-hour-wage": "Hourly"}.get(str(period).lower(), period),
            "salary_source_interval": period}


def normalize_jobicy(payload):
    if not isinstance(payload, dict) or payload.get("success") is False or not isinstance(payload.get("jobs"), list):
        raise ValueError("invalid Jobicy envelope")
    jobs = payload["jobs"]
    if payload.get("jobCount") != len(jobs) or bool(payload.get("nextCursor")) != payload.get("hasMore"):
        raise ValueError("incomplete Jobicy paging metadata")
    return [_record("jobicy", row["id"], row["companyName"], row["jobTitle"],
                    _url(row["url"], {"jobicy.com"}, "/jobs/"), attribution="Jobicy",
                    description=_text(row.get("jobDescription")), location=row.get("jobGeo"),
                    workplace="remote", employment_type=_employment(row.get("jobTypeSlugs") or []),
                    career_level=row.get("jobLevel"), published_at=row.get("pubDate"),
                    identity_hint=row.get("companySlug"), **_salary(row.get("salaryMin"), row.get("salaryMax"),
                    row.get("salaryCurrency"), row.get("salaryPeriod"))) for row in jobs]


def _employment(values):
    normalized = {re.sub(r"[\s-]+", "", value.lower()) for value in values if isinstance(value, str)}
    return {"fulltime": "full-time", "parttime": "part-time"}.get(next(iter(normalized))) if len(normalized) == 1 else None


def normalize_lever(page, board):
    name, ownership = BOARDS[board]
    if not isinstance(page, list):
        raise ValueError("invalid Lever response")
    result = []
    for row in page:
        categories = row.get("categories") or {}
        salary = row.get("salaryRange") or {}
        hosts = {"jobs.lever.co", "jobs.eu.lever.co"}
        prefix = f"/{board}/{row['id']}"
        url = _url(row["hostedUrl"], hosts, prefix)
        if urlsplit(url).path.rstrip("/") != prefix:
            raise ValueError("Lever listing ID does not match source URL")
        locations = categories.get("allLocations") or [categories.get("location")]
        sections = [(item.get("text") or "", _text(item.get("content"))) for item in row.get("lists", [])]
        requirements = "\n".join(text for heading, text in sections if re.search(
            r"qualif|required|requirements|about you|you have|experience|bring|looking for|skills",
            heading, re.I) and not re.search(r"preferred|nice.to.have|bonus|we offer", heading, re.I))
        duties = "\n".join(text for heading, text in sections if re.search(
            r"responsibilit|you.ll do|you will do|the role", heading, re.I))
        result.append(_record("lever", row["id"], name, row["text"], url, attribution="Lever",
                              ownership_url=ownership, identity_hint=board,
                              description="\n".join(filter(None, [row.get("descriptionPlain"), duties])),
                              requirements=requirements, location=" / ".join(filter(None, locations)),
                              workplace=row.get("workplaceType"), employment_type=_employment([categories.get("commitment")]),
                              **_salary(salary.get("min"), salary.get("max"), salary.get("currency"), salary.get("interval"))))
    return result


@contextmanager
def _database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS polls (source TEXT PRIMARY KEY, requested TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS sector_employers (
                   key TEXT PRIMARY KEY, name TEXT NOT NULL, evidence TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS sector_jobs (
                   source TEXT, job_id TEXT, employer_key TEXT, record TEXT, first_seen TEXT,
                   last_seen TEXT, PRIMARY KEY(source, job_id))""")
        db.execute("CREATE TABLE IF NOT EXISTS sector_snapshots (id TEXT PRIMARY KEY)")
        yield db


def reserve_jobicy(path, now):
    with _database(path) as db:
        previous = db.execute("SELECT requested FROM polls WHERE source='jobicy'").fetchone()
        if previous and (now - datetime.fromisoformat(previous[0])).total_seconds() < 3600:
            raise ValueError("Jobicy polling interval has not elapsed; replay a local snapshot instead")
        db.execute("INSERT OR REPLACE INTO polls VALUES ('jobicy', ?)", (now.isoformat(),))


def save_snapshot(path, rows, snapshot_id, observed=None):
    observed = observed or datetime.now(timezone.utc).isoformat()
    unique = {}
    for row in rows:
        key = (row["source"], row["job_id"])
        if key in unique and row != unique[key]:
            raise ValueError("conflicting duplicate provider ID")
        unique[key] = row
    with _database(path) as db:
        fresh = db.execute("INSERT OR IGNORE INTO sector_snapshots VALUES (?)", (snapshot_id,)).rowcount
        added = employers = 0
        if fresh:
            for (source, key), row in unique.items():
                hint = row.get("identity_hint")
                employer = f"{source}:{hint}" if hint else f"{source}:unresolved:{row['agency'].casefold()}"
                employers += db.execute("INSERT OR IGNORE INTO sector_employers VALUES (?, ?, ?)",
                                        (employer, row["agency"], row.get("ownership_url") or hint)).rowcount
                added += db.execute("INSERT OR IGNORE INTO sector_jobs VALUES (?, ?, ?, ?, ?, ?)",
                                    (source, key, employer, json.dumps(row), observed, observed)).rowcount
                db.execute("""UPDATE sector_jobs SET employer_key=?, record=?, last_seen=?
                           WHERE source=? AND job_id=? AND last_seen <= ?""",
                           (employer, json.dumps(row), observed, source, key, observed))
        total = db.execute("SELECT count(*) FROM sector_jobs").fetchone()[0]
    return {"received": len(rows), "unique": len(unique), "new": added, "stored": total,
            "new_source_employer_records": employers}


def _snapshot(path, raw):
    encoded = json.dumps(raw, sort_keys=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(encoded)


def replay(database, snapshot):
    encoded = snapshot.read_bytes()
    raw = json.loads(encoded)
    rows = []
    for feed in raw["feeds"]:
        for page in feed["pages"]:
            rows.extend(normalize_jobicy(page) if feed["source"] == "jobicy"
                        else normalize_lever(page, feed["board"]))
    snapshot_id = NORMALIZATION_VERSION + ":" + hashlib.sha256(encoded).hexdigest()
    return save_snapshot(database, rows, snapshot_id, raw["observed"])


def live(database, snapshot, provider, limit):
    if not 1 <= limit <= 100 or snapshot.exists():
        raise ValueError("use a fresh snapshot file and a limit from 1 to 100")
    now = datetime.now(timezone.utc)
    raw = {"observed": now.isoformat(), "feeds": []}
    failures = 0
    if provider == "jobicy":
        reserve_jobicy(database, now)
        pages, seen, remaining = [], set(), limit
        params = {"count": limit, "geo": "usa", "industry": INDUSTRIES}
        while remaining:
            payload = get_json("jobicy.com", "/api/jobs", params | {"count": remaining})
            rows = normalize_jobicy(payload)
            if len(rows) > remaining:
                raise SourceUnavailable("Jobicy exceeded requested bound")
            pages.append(payload)
            remaining -= len(rows)
            cursor = payload["nextCursor"]
            if cursor is None or not remaining:
                break
            if not rows or not isinstance(cursor, str) or cursor in seen or len(pages) >= 5:
                raise SourceUnavailable("Jobicy cursor did not advance or page ceiling reached")
            seen.add(cursor)
            params["cursor"] = cursor
            sleep(2)
        raw["feeds"].append({"source": provider, "pages": pages})
    else:
        for board in BOARDS:
            pages, seen = [], set()
            try:
                for offset in range(0, 500, 50):
                    if pages or raw["feeds"] or failures:
                        sleep(2)
                    page = get_json("api.lever.co", "/v0/postings/" + board,
                                    {"mode": "json", "skip": offset, "limit": 50})
                    ids = {row["job_id"] for row in normalize_lever(page, board)}
                    if seen & ids or len(ids) != len(page) or len(page) > 50:
                        raise ValueError("Lever repeated or invalid page")
                    pages.append(page)
                    seen.update(ids)
                    if len(page) < 50:
                        break
                else:
                    raise ValueError("Lever page ceiling reached")
            except (SourceUnavailable, ValueError, KeyError, TypeError) as exc:
                failures += 1
                if re.search(r"HTTP (?:401|403|429)\b", str(exc)):
                    break
                continue
            raw["feeds"].append({"source": provider, "board": board, "pages": pages})
    if not raw["feeds"]:
        raise SourceUnavailable("no provider feed completed")
    _snapshot(snapshot, raw)
    return replay(database, snapshot) | {"completed_feeds": len(raw["feeds"]), "failed_feeds": failures,
                                         "eligible_boards": len(BOARDS) if provider == "lever" else 0}
