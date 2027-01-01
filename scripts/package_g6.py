"""Assemble the local G6 qualification handoff without contacting providers."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import random
import sqlite3
from contextlib import closing
import time
from urllib.parse import urlencode
from zipfile import ZipFile, ZIP_DEFLATED

from discovery import nyc, sector
from discovery.assessment import assess_corpus
from discovery.candidate import build_snapshot
from discovery.corpus import _ambiguities, _encoded, _sha, build_corpus, write_frozen_bytes
from discovery.evidence_audit import audit_run
from discovery.vacancy_evidence import normalized, blocks, professional_blocks_only

IDENTIFIER = "E003-G6-01"
SEED = 20270101


def read(path):
    return json.loads(path.read_bytes())


def save(path, document):
    write_frozen_bytes(path, _encoded(document))


def build_live_corpus(capture, receipts):
    scope = "Bounded approved US Jobicy feed, five previously verified Lever boards, and external NYC Open Data sample"
    declarations = []
    for provider in ("jobicy", "lever"):
        if receipts[provider]["state"] == "captured":
            snapshot = f"{provider}-snapshot.json"
            boards = [None] if provider == "jobicy" else list(sector.BOARDS)
            declarations.extend({"provider": provider, "board": board, "snapshot": snapshot, "permission": "public_read_only"}
                                for board in boards)
    observed = [read(capture / f"{provider}-snapshot.json")["observed"] for provider, receipt in receipts.items() if receipt["state"] == "captured"]
    now = max(observed or [receipt["started_at"] for receipt in receipts.values()], key=datetime.fromisoformat)
    spec = {"schema_version": "e003-discovery-spec-v1", "network_mode": "offline", "scope": scope,
            "as_of": now, "max_age_hours": 24, "max_postings": 2700, "feeds": declarations}
    if declarations:
        corpus = build_corpus(spec, capture)
    else:
        corpus = {"schema_version": "e003-corpus-v1", "discovery_spec_version": spec["schema_version"],
                  "provider_normalization_version": sector.NORMALIZATION_VERSION, "network_mode": "offline",
                  "as_of": now, "scope": scope, "max_age_hours": 24, "max_postings": 2700,
                  "coverage_state": "partial", "coverage": [], "postings": []}
    for provider in ("lever", "jobicy", "nyc"):
        if receipts[provider]["state"] != "captured":
            corpus["coverage"].append({"provider": provider, "board": None, "status": "failed", "freshness": "unknown",
                                       "received": 0, "unique": 0, "duplicates": 0})
    if receipts["nyc"]["state"] == "captured":
        payload_bytes = (capture / "nyc-snapshot.json").read_bytes()
        payload = json.loads(payload_bytes)
        rows = nyc.normalize(payload["rows"], 100)
        seen = {}
        for index, raw in enumerate(payload["rows"], 1):
            key = raw["job_id"]
            if key in seen:
                if seen[key]["content_hash"] != _sha(_encoded(raw)):
                    raise ValueError("NYC same-ID observations differ in source fields")
                seen[key]["observations"].append({"snapshot_sha256": _sha(payload_bytes), "observed_at": payload["observed"],
                                                  "page": 1, "row": index})
                continue
            row = rows[key]
            agency = normalized(row["agency"])
            agency_id = _sha(agency.encode())[:20]
            query = urlencode({"$where": f"job_id = '{key}' AND posting_type = 'External'"})
            fields = {"descriptionPlain": raw.get("job_description"), "jobGeo": raw.get("work_location"),
                      "lists": [{"text": "Minimum qualifications", "content": "<p>" + escape(raw.get("minimum_qual_requirements") or "") + "</p>"}],
                      "salaryMin": raw.get("salary_range_from"), "salaryMax": raw.get("salary_range_to"),
                      "salaryPeriod": raw.get("salary_frequency"),
                      "jobType": row["employment_type"], "career_level": raw.get("career_level")}
            seen[key] = {"posting_id": f"nyc:{key}", "employer_id": f"nyc:agency:{agency_id}",
                         "title": row["title"], "employer_name": row["agency"],
                         "employer_identity": {"basis": "nyc_agency_label"},
                         "provider": "nyc", "provider_posting_id": key, "board_id": "nyc:dcas",
                         "source_url": f"https://{nyc.HOST}/resource/kpav-sd4t.json?{query}",
                         "application_url": None, "listing_state": "observed_in_bounded_dataset_not_live_reverified",
                         "content_hash": _sha(_encoded(raw)), "source_fields": fields,
                         "observations": [{"snapshot_sha256": _sha(payload_bytes), "observed_at": payload["observed"],
                                           "page": 1, "row": index}]}
        corpus["postings"].extend(seen.values())
        corpus["coverage"].append({"provider": "nyc", "board": "dcas", "status": "bounded", "freshness": "fresh",
                                   "snapshot_sha256": _sha(payload_bytes), "observed_at": payload["observed"],
                                   "pages": 1, "received": len(payload["rows"]), "unique": len(seen),
                                   "duplicates": len(payload["rows"]) - len(seen)})
    corpus["postings"].sort(key=lambda p: p["posting_id"])
    corpus["employer_ambiguities"], corpus["vacancy_duplicate_candidates"] = _ambiguities(corpus["postings"])
    corpus["coverage_state"] = "partial"
    return corpus


def histories(original, clone, corpus):
    frozen = read(clone / "exports/e003-g4/private-g4-inputs.json")
    raw = (original / "private/sector-context.json").read_bytes()
    context = json.loads(raw)
    old_corpus = read(clone / "exports/e003-g1/historical-corpus.json")
    lever_urls = {row["source_url"].lower().rstrip("/"): row for row in old_corpus["postings"] + corpus["postings"]
                  if row["provider"] == "lever"}
    links = defaultdict(list)
    history = frozen["history"] | {"events": []}
    submitted_employers = set()
    old_keys = {row["posting_id"] for row in old_corpus["postings"]}
    old_employers = {row["employer_id"] for row in old_corpus["postings"]}
    old_names = {normalized(row["employer_name"]) for row in old_corpus["postings"]}
    nyc_database = original / "data/nyc-vacancies.sqlite3"
    if nyc_database.exists():
        with closing(sqlite3.connect(nyc_database.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            for job_id, data in db.execute("SELECT job_id, record FROM nyc_vacancies"):
                agency = normalized(json.loads(data)["agency"])
                old_keys.add(f"nyc:{job_id}")
                old_employers.add(f"nyc:agency:{_sha(agency.encode())[:20]}")
                old_names.add(agency)
    previous_shapes = defaultdict(set)
    for row in old_corpus["postings"]:
        previous_shapes[signature(row)].add(row["posting_id"])
    for index, role in enumerate(context["tracker"]["roles"]):
        matched = {lever_urls[url.lower().rstrip("/")]["posting_id"]: lever_urls[url.lower().rstrip("/")]
                   for url in role.get("lever_urls", []) if url.lower().rstrip("/") in lever_urls}
        post = next(iter(matched.values())) if len(matched) == 1 else None
        state = role["state"] if role["state"] in {"submitted", "prepared", "rejected", "known"} else "unknown"
        if post and state == "submitted":
            submitted_employers.add(post["employer_id"])
        if post:
            links[post["posting_id"]].append(state)
        history["events"].append({"event_id": f"legacy-role-{index+1}", "employer_id": post["employer_id"] if post else None,
                                  "employer_label": role["employer_name"] or None, "posting_id": post["posting_id"] if post else None,
                                  "status": state, "date": None, "provenance": {"source": "local-sector-context",
                                  "locator": f"tracker.roles[{index}]"}})
    assert raw == (original / "private/sector-context.json").read_bytes()
    return frozen, history, links, submitted_employers, old_keys, old_employers, old_names, previous_shapes


def location(post):
    fields = post["source_fields"]
    return (fields.get("jobGeo") or fields.get("categories", {}).get("location") or "")


def signature(post):
    return normalized(post["employer_name"]), normalized(post["title"]), normalized(location(post))


def employer_reports(posts, old_keys, old_employers, old_names, archive_shapes, links, submitted_employers):
    current_shapes = defaultdict(list)
    employers, outcomes = {}, {}
    for row in posts.values():
        current_shapes[signature(row)].append(row["posting_id"])
    for key, row in posts.items():
        employer = row["employer_id"]
        name = row["employer_name"]
        possible = (set(current_shapes[signature(row)]) | archive_shapes[signature(row)]) - {key}
        prior = sorted(set(links.get(key, [])))
        outcomes[key] = {"posting_id": key, "employer_id": employer, "seen_in_supported_archive": key in old_keys,
                         "prior_exact_vacancy_states": prior, "prior_exact_employer_submission": employer in submitted_employers,
                         "potential_duplicate_or_repost_ids": sorted(possible),
                         "identity_status": "alias_review" if possible else "source_scoped_only",
                         "application_reconciliation": "exact_archived_url_match" if prior else "unresolved_not_confirmed_new"}
        item = employers.setdefault(employer, {"employer_id": employer, "name": name, "provider": row["provider"],
                                     "seen_source_id_in_archive": employer in old_employers,
                                     "name_seen_in_archive": normalized(name) in old_names,
                                     "prior_exact_employer_submission": employer in submitted_employers, "posting_ids": []})
        item["posting_ids"].append(key)
    return employers, outcomes


def handoff_row(row, post, outcome):
    fields = post["source_fields"]
    return {"posting_id": row["posting_id"], "employer_id": row["employer_id"], "employer": post["employer_name"],
            "title": post["title"], "location": location(post) or None,
            "workplace": fields.get("workplaceType") or ("remote_feed_label_not_eligibility" if post["provider"] == "jobicy" else None),
            "vacancy_url": post["source_url"] if post["provider"] != "nyc" else None,
            "source_url": post["source_url"], "application_url": post["application_url"], "source": post["provider"],
            "publication_date": fields.get("pubDate") or fields.get("createdAt"),
            "publication_date_basis": "jobicy_pubDate" if fields.get("pubDate") else "lever_createdAt_not_verified_publication" if fields.get("createdAt") else "unknown",
            "source_fields": fields, "original_content_hash": post["content_hash"], "observations": post["observations"],
            "compensation": row["compensation"], "review_rank": row["review_rank"], "professional_match": row["professional_match"],
            "candidate_evidence_refs": row["confirmed_evidence_refs"], "requirements": row["requirements"],
            "confirmed_conflicts": [name for name, check in row["checks"].items()
                                    if check["verdict"] == "unmet" and check.get("policy", {}).get("mode") != "preference"],
            "geography": row["checks"].get("geography"), "history": outcome,
            "decision": row["decision"], "screening_state": row["screening_state"], "reasons": row["reasons"],
            "open_questions": row["blocking_questions"], "independently_qualified": False}


def review_sample(priority, assessment, posts):
    top = {row["posting_id"] for row in priority[:50]}
    groups = defaultdict(list)
    for row in assessment["decisions"]:
        category = ("excluded" if row["decision"] == "ineligible" else "suppressed" if row["decision"] == "suppressed"
                    else "transferable" if row["professional_match"]["classification"] == "transferable"
                    else "shortlisted" if row["posting_id"] in top else "borderline")
        groups[category].append(row["posting_id"])
    rng = random.Random(SEED)
    sample = [(category, key) for category, keys in sorted(groups.items()) for key in rng.sample(sorted(keys), min(12, len(keys)))]
    rng.shuffle(sample)
    blinded, legend = [], []
    for index, (category, key) in enumerate(sample, 1):
        post = posts[key]
        code = f"R{index:03d}"
        blinded.append({"sample_id": code, "title": post["title"],
                        "professional_text": [line for _, _, line in professional_blocks_only(blocks(post["source_fields"]))],
                        "independent_judgment": None})
        legend.append({"sample_id": code, "posting_id": key, "unblinded_stratum": category})
    return blinded, legend, {name: sum(1 for category, _ in sample if category == name)
                              for name in ("shortlisted", "borderline", "excluded", "transferable", "suppressed")}


def page(top, unique, metrics):
    rows = []
    for row in unique:
        title = escape(row["title"])
        employer = escape(row["employer"])
        url = row["source_url"]
        link = f'<a href="{escape(url, quote=True)}">{title}</a>' if url.startswith("https://") else title
        questions = "".join(f"<li>{escape(question)}</li>" for question in row["open_questions"])
        rows.append(f'<details><summary>{link} · {employer}</summary><p>{escape(row["location"] or "Location unresolved")}</p>'
                    f'<p>Evidence score: {row["professional_match"]["score"]}; {escape(row["screening_state"])}</p><ul>{questions}</ul></details>')
    return ("<!doctype html><html lang=en><meta charset=utf-8><title>G6 independent review</title>"
            "<style>body{font:17px system-ui;max-width:850px;margin:3rem auto;padding:0 1rem;color:#163044}"
            "details{padding:.7rem;border-bottom:1px solid #ccd6dc}a{color:#006688}</style>"
            f"<h1>G6 independent review</h1><p>{metrics['unique_vacancies']} vacancies; {len(top)} ranked for review; "
            f"{len(unique)} employer review representatives. No independently qualified opportunities.</p>"
            '<p><a href="Qualification_Package.json">Qualification package</a> · '
            '<a href="Vacancy_Inventory.json">Full inventory</a></p>' + "".join(rows) + "</html>")


def run(original, capture, output):
    start = time.perf_counter()
    clone = Path.cwd()
    output.mkdir(parents=True, exist_ok=True)
    receipts = {name: read(capture / f"{name}-receipt.json") for name in ("lever", "jobicy", "nyc")}
    corpus = build_live_corpus(capture, receipts)
    posts = {row["posting_id"]: row for row in corpus["postings"]}
    frozen, history, links, submitted, old_keys, old_employers, old_names, shapes = histories(original, clone, corpus)
    employers, reconciliation = employer_reports(posts, old_keys, old_employers, old_names, shapes, links, submitted)
    corpus_bytes = _encoded(corpus)
    bundle = build_snapshot(corpus_bytes, frozen["profile"], frozen["policy"], history)
    assessment_start = time.perf_counter()
    assessment = assess_corpus(corpus_bytes, bundle)
    screening_time = time.perf_counter() - assessment_start
    audit_run(corpus_bytes, bundle, assessment, _sha(corpus_bytes))
    priority = sorted((row for row in assessment["decisions"] if row["review_rank"] is not None),
                      key=lambda row: row["review_rank"])
    candidates = {row["posting_id"]: handoff_row(row, posts[row["posting_id"]], reconciliation[row["posting_id"]])
                  for row in assessment["decisions"]}
    top = [candidates[row["posting_id"]] for row in priority[:100]]
    groups = defaultdict(list)
    for row in priority:
        groups[normalized(posts[row["posting_id"]]["employer_name"])].append(row["posting_id"])
    # Group only for review-slot allocation; a coincident label is not an employer merge.
    unique = []
    for key_list in groups.values():
        row = candidates[key_list[0]].copy()
        row["review_slot_not_confirmed_new"] = True
        row["alternatives"] = [{"posting_id": key, "title": candidates[key]["title"], "source_url": candidates[key]["source_url"],
                                "decision": candidates[key]["decision"], "employer_identity_unresolved":
                                candidates[key]["employer_id"] != row["employer_id"]} for key in key_list[1:]]
        unique.append(row)
    unique = unique[:50]
    blind, legend, strata = review_sample(priority, assessment, posts)
    requests = [json.loads(line) for line in (capture / "requests.jsonl").read_bytes().splitlines()] if (capture / "requests.jsonl").exists() else []
    observations = sum(row["received"] for row in corpus["coverage"])
    repeats = sum(row["duplicates"] for row in corpus["coverage"])
    metrics = {"experiment_id": IDENTIFIER, "corpus_sha256": _sha(corpus_bytes), "sources": receipts,
               "vacancies_retrieved": observations, "unique_vacancies": len(posts),
               "provider_counts": dict(Counter(row["provider"] for row in posts.values())),
               "source_scoped_employers": len(employers), "normalized_employer_labels": len({normalized(item["name"]) for item in employers.values()}),
               "unseen_source_employer_ids": sum(not item["seen_source_id_in_archive"] for item in employers.values()),
               "unseen_employer_labels_and_source_ids": sum(not item["seen_source_id_in_archive"] and not item["name_seen_in_archive"] for item in employers.values()),
               "unseen_vacancy_keys": sum(not row["seen_in_supported_archive"] for row in reconciliation.values()),
               "repeat_observations": repeats, "duplicate_percentage": round(repeats * 100 / observations, 2) if observations else None,
               "potential_duplicate_or_repost_rows": sum(bool(row["potential_duplicate_or_repost_ids"]) for row in reconciliation.values()),
               "prior_exact_vacancy_submissions": sum("submitted" in row["prior_exact_vacancy_states"] for row in reconciliation.values()),
               "prior_exact_submitted_employer_rows": sum(row["prior_exact_employer_submission"] for row in reconciliation.values()),
               "geography": dict(Counter(row["checks"].get("geography", {}).get("verdict", "unassessed") for row in assessment["decisions"])),
               "professional_matching": dict(Counter(row["professional_match"]["classification"] for row in assessment["decisions"])),
               "decision_counts": assessment["decision_counts"], "review_queue": len(priority),
               "unresolved_requirement_rows": sum(any(req["verdict"] == "unknown" for req in row["requirements"])
                                                  for row in assessment["decisions"]),
               "mandatory_check_unknown_rows": sum(row["checks"].get("mandatory", {}).get("verdict") == "unknown"
                                                   for row in assessment["decisions"]),
               "screening_clearances": assessment["screening_counts"].get("cleared", 0), "independently_qualified": 0,
               "source_get_attempts": len(requests), "source_gets_by_provider": dict(Counter(row["source"] for row in requests)),
               "source_seconds_sum": round(sum(receipt["elapsed_s"] for receipt in receipts.values()), 3),
               "screening_seconds": round(screening_time, 3),
               "screening_vacancies_per_minute": round(len(posts) * 60 / screening_time, 1) if posts else None,
               "ranked_top_limit": len(top), "unique_employer_review_limit": len(unique), "blinded_strata": strata,
               "input_versions": bundle["versions"], "candidate_evidence_coverage": "derived unconfirmed context; no current primary evidence",
               "history_coverage": "partial archived Tracker context; current application ledger unavailable"}
    items = {
        "Vacancy_Inventory.json": corpus,
        "Ranked_Top_100.json": top,
        "Unique_Employer_Top_50.json": unique,
        "Employer_Discovery.json": list(employers.values()),
        "Duplicate_History_Reconciliation.json": list(reconciliation.values()),
        "Qualification_Package.json": {"experiment_id": IDENTIFIER, "purpose": "independent review only",
                                       "corpus_sha256": metrics["corpus_sha256"], "input_versions": bundle["versions"],
                                       "history_coverage": metrics["history_coverage"], "records": unique},
        "Blinded_Review_Key.local.json": legend,
        "Assessment.local.json": assessment,
        "Candidate_Inputs.local.json": bundle,
    }
    for name, data in items.items():
        save(output / name, data)
    write_frozen_bytes(output / "Blinded_Review.jsonl", b"".join(_encoded(row) + b"\n" for row in blind))
    write_frozen_bytes(output / "Review.html", page(top, unique, metrics).encode())
    ship = [name for name in items if not name.endswith(".local.json")] + ["Blinded_Review.jsonl", "Review.html"]
    save(output / "Archive_Manifest.json", {"experiment_id": IDENTIFIER, "files": {
        name: _sha((output / name).read_bytes()) for name in ship}})
    ship.append("Archive_Manifest.json")
    zip_tmp = output / "Qualification_Package.building.zip"
    with ZipFile(zip_tmp, "x", compression=ZIP_DEFLATED) as archive:
        for name in ship:
            archive.write(output / name, name)
    zip_path = output / "Qualification_Package.zip"
    write_frozen_bytes(zip_path, zip_tmp.read_bytes())
    zip_tmp.unlink()
    with ZipFile(zip_path) as archive:
        assert archive.testzip() is None and set(archive.namelist()) == set(ship)
        assert all(archive.read(name) == (output / name).read_bytes() for name in ship)
    metrics["package_and_screening_seconds"] = round(time.perf_counter() - start, 3)
    save(output / "Performance.json", metrics)
    save(output / "Manifest.json", {"experiment_id": IDENTIFIER, "files": {
        file.name: sha256(file.read_bytes()).hexdigest() for file in sorted(output.iterdir()) if file.is_file()}})
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run(args.original, args.capture, args.out)
