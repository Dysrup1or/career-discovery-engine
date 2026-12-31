"""Run the frozen, offline private-sector calibration and export a review bundle."""
import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from hashlib import sha256
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from discovery.calibration import WEIGHTS, extract_pay, extract_requirements, geography, pay_status, score, source_blocks
from discovery.screening import load_policy
from discovery.sector import normalize_jobicy, normalize_lever

SUPPRESSED = {"prior_submitted_role", "prior_prepared_role", "prior_rejected_role",
              "prior_employer_activity", "ambiguous_employer"}
KEEP_CONFLICTS = {"employer_excluded", "occupation_excluded", "internal_only", "employment_type_conflict"}
def load_diagnostics(path=Path("private/e002-diagnostics.json")):
    if not path.exists():
        return set()
    rows = _json(path)
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or row.keys() != {"source", "job_id"}
        or row["source"] not in ("jobicy", "lever") or not isinstance(row["job_id"], str)
        for row in rows
    ):
        raise ValueError("invalid E002 diagnostic posting list")
    return {key(row) for row in rows}


def key(row):
    return row["source"], row["job_id"]


def _json(path):
    return json.loads(path.read_bytes())


def _rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]


def read_snapshot(path):
    for feed in _json(path)["feeds"]:
        for page in feed["pages"]:
            if feed["source"] == "jobicy":
                yield from zip(normalize_jobicy(page), page["jobs"], strict=True)
            elif feed["source"] == "lever":
                yield from zip(normalize_lever(page, feed["board"]), page, strict=True)
            else:
                raise ValueError("unsupported snapshot provider")


def weights_from(path):
    weights = _json(path) if path else WEIGHTS
    if (not isinstance(weights, dict) or weights.keys() != WEIGHTS.keys() or
            any(type(weight) is not int or not 0 <= weight <= 100 for weight in weights.values()) or
            sum(weights.values()) != 100):
        raise ValueError("weights must be the eight named nonnegative integers summing to 100")
    return weights


def shortlist(rows, count):
    employers = {}
    for row in rows:
        match = row.get("tracker_match") or {}
        if row["hard_conflicts"] or match.get("status") in SUPPRESSED:
            continue
        if row.get("nonlocal_market") or row["ranking"]["components"]["functional"] <= 0:
            continue
        employer = match.get("employer_id") or row["agency"].strip().casefold()
        employers.setdefault(employer, row)
    return list(employers.values())[:count]


def review(record, raw, baseline, policy, weights):
    blocks = source_blocks(raw)
    req = extract_requirements(raw, blocks)
    geo = geography(record, blocks)
    pay = extract_pay(raw, record, blocks)
    status = pay_status(pay, geo["status"], policy["annual_base_floor_usd"])
    hard = [r["code"] for r in baseline["reasons"] if r["level"] == "conflict" and r["code"] in KEEP_CONFLICTS]
    if geo["status"] == "conflict":
        hard.append("ny_remote_excluded")
    if status == "below":
        hard.append("base_salary_below_floor")
    for item in req["evidence"]:
        if ("vehicle" in item["kinds"] and item["modality"] == "mandatory"
                and item["confidence"] == "explicit" and not policy["personal_vehicle_available"]):
            hard.append("personal_vehicle_required")
            break
    country = raw.get("country")
    # Source country is a review signal, not a hard residency finding.
    nonlocal_market = bool(country and country != "US" and geo["status"] != "plausible")
    return {k: v for k, v in baseline.items() if k not in {"reasons", "ranking", "outcome"}} | {
        "experiment": "E002", "outcome": "conflict_review" if hard else "review",
        "requirements": req, "geography": geo, "compensation": pay, "pay_floor_status": status,
        "hard_conflicts": hard, "nonlocal_market": nonlocal_market, "provider_country": country,
        "ranking": score(record, blocks, req, geo["status"], status, weights),
        "review_checks": [r for r in baseline["reasons"] if r["code"] in {
            "employment_type_unverified", "employment_type_conflict", "eligibility_unknown", "internal_only"}],
        "source_projection": {"stored_requirements": bool(record.get("requirements")),
                              "stored_structured_pay": bool(record.get("salary_from")),
                              "raw_fields": sorted(raw), "source_evidence_blocks": len(blocks)},
    }


def coverage(rows, old):
    result = {}
    for source in sorted({r["source"] for r in rows}):
        selected = [r for r in rows if r["source"] == source]
        result[source] = {
            "postings": len(selected),
            "E001_requirements_missing": sum(any(x["code"] == "requirements_missing" for x in old[key(r)]["reasons"])
                                              for r in selected),
            "E002_requirements": dict(Counter(r["requirements"]["status"] for r in selected)),
            "E002_mandatory_candidate_postings": sum(any(x["modality"] == "mandatory"
                                                        for x in r["requirements"]["evidence"]) for r in selected),
            "stored_structured_pay": sum(r["source_projection"]["stored_structured_pay"] for r in selected),
            "E002_description_numeric": sum(any(x["basis"] == "source_text" and x["high"] is not None
                                               for x in r["compensation"]) for r in selected),
            "E002_any_numeric": sum(any(x["high"] is not None for x in r["compensation"]) for r in selected),
            "E002_numeric_by_kind": dict(Counter(k for r in selected for k in
                                                {x["kind"] for x in r["compensation"] if x["high"] is not None})),
            "E002_components_by_kind": dict(Counter(k for r in selected for k in
                                                     {x["kind"] for x in r["compensation"]})),
            "E002_floor": dict(Counter(r["pay_floor_status"] for r in selected)),
        }
    return result


def _dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _jsonl(path, rows):
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def _page(path, title, body):
    nav = " · ".join(f'<a href="{file}">{label}</a>' for file, label in (
        ("index.html", "Start"), ("shortlist.html", "Shortlist"), ("review.html", "Full review"),
        ("comparison.html", "E001 vs E002"), ("coverage.html", "Coverage")))
    path.write_text(f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{escape(title)} · E002</title>
<style>
body{{font:16px/1.55 system-ui,sans-serif;margin:2rem auto;padding:0 1rem;max-width:76rem;color:#182631}}
nav,article{{padding:1rem 1.25rem;border:1px solid #ced9df;border-radius:.65rem;margin:1rem 0}}
a{{color:#07587a}}summary{{cursor:pointer}}p{{max-width:85ch}}pre{{white-space:pre-wrap;overflow-wrap:anywhere}}
small{{color:#425966}}h2{{margin:.2rem 0}}section{{margin-bottom:2rem}}
</style><nav aria-label="Review pages">{nav}</nav><main><h1>{escape(title)}</h1>{body}</main></html>
""", encoding="utf-8")


def _card(row, brief=False):
    identity = "-".join(key(row))
    name = escape(f'{row["agency"]} — {row["title"]}')
    location = escape(row.get("location") or "Location not reported")
    url = row["source_url"]
    source = escape(row["attribution"] or row["source"])
    link = (f'<a href="{escape(url, quote=True)}" rel="noreferrer">{source}</a>'
            if urlsplit(url).scheme == "https" else source)
    components = " · ".join(f"{field}: {value:g}" for field, value in row["ranking"]["components"].items())
    pay = [f'{p["kind"]}: {p["low"] if p["low"] is not None else "?"} to '
           f'{p["high"]} {p["currency"] or "currency unknown"} ({p["period"] or "cadence unknown"})'
           for p in row["compensation"] if p["high"] is not None]
    conflicts = ", ".join(row["hard_conflicts"]) or "none established"
    evidence = escape(json.dumps({
        "geography": row["geography"], "requirements": row["requirements"], "compensation": row["compensation"],
        "ranking": row["ranking"], "other_review_checks": row["review_checks"],
    }, ensure_ascii=False, indent=2))
    details = (f'<p><a href="review.html#{escape(identity)}">Evidence and review details</a></p>' if brief else
               f"<details><summary>Evidence and review details</summary><pre>{evidence}</pre></details>")
    return f"""<article id="{escape(identity)}"><h2>{name}</h2>
<p>{link} · {location} · E002 inventory #{row['e002_rank']} ({row['ranking']['score']})</p>
<p><small>{escape(components)}</small></p>
<p>Location: {escape(row['geography']['status'])} · Tracker: {escape(row.get('tracker_match', {}).get('status', 'not_checked'))}
· Explicit conflicts: {escape(conflicts)}</p>
<p>Pay floor: {escape(row['pay_floor_status'])} · {escape('; '.join(dict.fromkeys(pay)) or 'No amount extracted')}</p>
{details}</article>"""


def run(database, snapshots, baseline_dir, policy_path, weight_path, output):
    if output.exists():
        raise ValueError("choose a fresh experiment output directory")
    diagnostic_keys = load_diagnostics()
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        inventory = [json.loads(raw) | {"first_seen": first, "last_seen": last} for raw, first, last in db.execute(
            "SELECT record, first_seen, last_seen FROM sector_jobs")]
    original = {}
    for path in snapshots:
        for normalized, raw in read_snapshot(path):
            token = key(normalized)
            if token in original:
                raise ValueError("duplicate snapshot posting ID")
            original[token] = (normalized, raw)
    e001_primary = _rows(baseline_dir / "opportunities.jsonl")
    old = {key(r): r for filename in ("review.jsonl", "conflicts.jsonl", "opportunities.jsonl")
           for r in _rows(baseline_dir / filename)}
    if len(inventory) != len(original) or {key(r) for r in inventory} != original.keys() or old.keys() != original.keys():
        raise ValueError("snapshot, persisted inventory and E001 posting keys differ")
    for record in inventory:
        projected, _ = original[key(record)]
        if projected != {k: v for k, v in record.items() if k not in {"first_seen", "last_seen"}}:
            raise ValueError("snapshot does not reproduce persisted E001 projection")
        if old[key(record)]["source_url"] != record["source_url"]:
            raise ValueError("E001 source URL differs from persisted inventory")
    policy = load_policy(policy_path) | {"annual_base_floor_usd": _json(baseline_dir / "summary.json")["annual_base_floor_usd"]}
    weights = weights_from(weight_path)
    rows = [review(r, original[key(r)][1], old[key(r)], policy, weights) for r in inventory]
    rows.sort(key=lambda r: (-r["ranking"]["score"], *key(r)))
    for rank, row in enumerate(rows, 1):
        row["e002_rank"] = rank
    primary = shortlist(rows, 20)
    baseline_ranks = {key(r): i for i, r in enumerate(
        sorted(old.values(), key=lambda r: (-r["ranking"]["score"], *key(r))), 1)}
    before = {key(r): i for i, r in enumerate(e001_primary, 1)}
    after = {key(r): i for i, r in enumerate(primary, 1)}
    comparisons = [{"job_id": r["job_id"], "source": r["source"], "agency": r["agency"], "title": r["title"],
                    "e001_rank": baseline_ranks[key(r)], "e002_rank": r["e002_rank"], "e001_primary": before.get(key(r)),
                    "e002_primary": after.get(key(r)), "e001_score": old[key(r)]["ranking"]["score"],
                    "e002_score": r["ranking"]["score"], "e002_components": r["ranking"]["components"],
                    "alignment_evidence": r["ranking"]["evidence_ids"], "gaps": r["ranking"]["review_gaps"],
                    "pay_floor_status": r["pay_floor_status"], "geography": r["geography"]["status"],
                    "hard_conflicts": r["hard_conflicts"], "tracker": r.get("tracker_match", {}).get("status")}
                   for r in rows]
    counts = coverage(rows, old)
    inputs = [database, *snapshots, *(baseline_dir / f for f in (
        "review.jsonl", "conflicts.jsonl", "opportunities.jsonl", "summary.json"))]
    summary = {"postings": len(rows), "shortlist": len(primary), "baseline_shortlist": len(e001_primary),
               "shortlist_by_source": dict(Counter(r["source"] for r in primary)),
               "baseline_shortlist_by_source": dict(Counter(r["source"] for r in e001_primary)),
               "shortlist_geography_unverified": sum(r["geography"]["status"] == "unverified" for r in primary),
               "shortlist_overlap": len(before.keys() & after.keys()), "hard_conflicts": sum(bool(r["hard_conflicts"]) for r in rows),
               "weights": weights, "annual_base_floor_usd": policy["annual_base_floor_usd"],
               "policy_version": policy["version"], "sqlite_integrity": "ok",
               "input_sha256": {p.name: sha256(p.read_bytes()).hexdigest() for p in inputs}}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".e002-", dir=output.parent) as work:
        bundle = Path(work) / "bundle"
        bundle.mkdir()
        _jsonl(bundle / "opportunities.jsonl", primary)
        _jsonl(bundle / "review.jsonl", rows)
        _jsonl(bundle / "comparison.jsonl", comparisons)
        _dump(bundle / "coverage.json", counts)
        _dump(bundle / "summary.json", summary)
        intro = (f'<p>Reranked {len(rows)} saved vacancies without contacting providers. The {len(primary)} shortlist '
                 f'entries are exploration leads, not verified qualifications. '
                 f'{summary["shortlist_geography_unverified"]} need a location check. All alternatives and '
                 'conflicts remain in the full queue.</p><p>Check availability, location/commute, mandatory '
                 'experience, and applicable base pay before acting. Relevance points never establish eligibility.</p>')
        _page(bundle / "index.html", "Screening calibration E002", intro)
        _page(bundle / "shortlist.html", "Ranked exploratory shortlist",
              intro + "".join(_card(r, brief=True) for r in primary))
        _page(bundle / "review.html", "Full review queue", "".join(_card(r) for r in rows))
        _page(bundle / "coverage.html", "Extraction coverage",
              "<p>Counts are distinct postings per measure; categories overlap. Extracted means candidate spans "
              "found, not independently verified. Unresolved means source text exists but no signal was captured.</p>"
              f"<pre>{escape(json.dumps(counts, sort_keys=True, indent=2))}</pre>")
        _page(bundle / "comparison.html", "E001 vs E002",
              "<p>Ranks are across the same inventory; scores are not on the same scale. "
              "Primary ranks are after employer deduplication and history/conflict review. "
              '<a href="comparison.jsonl">All position changes</a>.</p>' +
              "".join(f'<article><h2>{escape(r["agency"])} — {escape(r["title"])}</h2>'
                      f'<p>Inventory: #{r["e001_rank"]} → #{r["e002_rank"]} · Shortlist: '
                      f'{r["e001_primary"] or "—"} → {r["e002_primary"] or "—"}</p>'
                      f'<pre>{escape(json.dumps({k: r[k] for k in ("e002_components", "gaps", "alignment_evidence", "pay_floor_status", "geography", "tracker")}, ensure_ascii=False, indent=2))}</pre></article>'
                      for r in comparisons if key(r) in diagnostic_keys))
        bundle.rename(output)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/private-sector.sqlite3"))
    parser.add_argument("--snapshot", action="append", type=Path)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    snapshots = args.snapshot or [Path("data/jobicy-pilot.json"), Path("data/lever-pilot.json")]
    try:
        print(json.dumps(run(args.db, snapshots, args.baseline, args.policy, args.weights, args.out), sort_keys=True))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
