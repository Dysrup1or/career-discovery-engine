"""Offline G5 replay and blinded stratified review sample, without loading live sources."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import random
import time

from discovery.assessment import assess_corpus
from discovery.evidence_audit import audit_run
from discovery.vacancy_evidence import blocks, professional_blocks_only

PIN = "480f9d50fbae476e7235da86f3160e08321416d5b7de0e72b28efd20680dcf6b"
SEED = 20270101


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write_json(path, item):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(item, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def write_rows(path, rows):
    with path.open("xb") as stream:
        for row in rows:
            stream.write(encoded(row) + b"\n")


def ordered(run):
    return sorted((r for r in run["decisions"] if r["review_rank"] is not None), key=lambda row: row["review_rank"])


def metrics(run, elapsed):
    rows = run["decisions"]
    priority = ordered(run)
    return {"evaluated": len(rows), "elapsed_seconds": round(elapsed, 3),
            "engine_vacancies_per_minute": round(len(rows) * 60 / elapsed, 1),
            "decisions": run["decision_counts"], "screening": run["screening_counts"],
            "professional_classifications": dict(Counter(r.get("professional_match", {}).get("classification", "not_measured") for r in rows)),
            "review_volume": len(priority),
            "review_reasons": dict(Counter(reason for row in priority for reason in row["reasons"])),
            "excluded_reasons": dict(Counter(reason for row in rows if row["decision"] == "ineligible" for reason in row["reasons"])),
            "first_25_employer_diversity": len({row["employer_id"] for row in priority[:25]}),
            "primary_count": sum(row["primary"] for row in rows), "qualified": sum(row["decision"] == "qualified" for row in rows),
            "compensation_amount_records": sum(any(x.get("low") is not None for x in row["compensation"]) for row in rows)}


def compare(prior, current):
    before = {r["posting_id"]: r for r in prior["decisions"]}
    after = {r["posting_id"]: r for r in current["decisions"]}
    assert before.keys() == after.keys()
    return {
        "changed_decision": sum(before[k]["decision"] != after[k]["decision"] for k in after),
        "changed_screening_state": sum(before[k]["screening_state"] != after[k]["screening_state"] for k in after),
        "changed_rank": sum(before[k]["review_rank"] != after[k]["review_rank"] for k in after),
        "changed_primary": sum(before[k]["primary"] != after[k]["primary"] for k in after),
        "top_overlap": {str(k): len({r["posting_id"] for r in ordered(prior)[:k]} &
                                  {r["posting_id"] for r in ordered(current)[:k]}) for k in (10,25,50)},
    }


def samples(output, latest, postings, old_selected):
    rng = random.Random(SEED)
    priority = ordered(latest)
    # Stratified review frame; the engine's order is withheld from the reviewer.
    top = {r["posting_id"] for r in priority[:50]}
    strata = defaultdict(list)
    for row in latest["decisions"]:
        key = row["posting_id"]
        shortlist = "top50" if key in top else "retained_outside_top50" if row["decision"] == "conditional" else row["decision"]
        strata[(postings[key]["provider"], shortlist)].append(key)
    chosen = []
    for (provider, stratum), ids in sorted(strata.items()):
        for key in rng.sample(sorted(ids), min(10, len(ids))):
            chosen.append((provider, stratum, key, len(ids)))
    rng.shuffle(chosen)
    blind, key_rows = [], []
    for index, (provider, stratum, key, frame) in enumerate(chosen, 1):
        post = postings[key]
        code = f"review-{index:03}"
        excerpts = [text for _, _, text in professional_blocks_only(blocks(post["source_fields"]))]
        blind.append({"sample_id": code, "title": post["title"], "professional_text": excerpts,
                      "independent_review": None})
        key_rows.append({"sample_id": code, "posting_id": key, "provider": provider,
                         "stratum": stratum, "stratum_size": frame,
                         "e002_primary": (provider, post["provider_posting_id"]) in old_selected})
    write_rows(output / "blinded-review.jsonl", blind)
    write_rows(output / "blinded-key-private.jsonl", key_rows)
    write_rows(output / "ranked-opportunity-sample.jsonl", [
        {"posting_id": row["posting_id"], "employer": postings[row["posting_id"]]["employer_name"],
         "title": postings[row["posting_id"]]["title"], "review_rank": row["review_rank"],
         "state": row["screening_state"], "professional_match": row["professional_match"],
         "reasons": row["reasons"], "source_url": row["source_url"], "compensation": row["compensation"]}
        for row in priority[:25]
    ])
    return {"seed": SEED, "size": len(chosen), "per_stratum_cap": 10,
            "selected_by_stratum": dict(Counter(f"{p}/{s}" for p,s,_,_ in chosen)),
            "frame": {f"{p}/{s}": len(ids) for (p,s),ids in strata.items()},
            "missing_strata": [state for state in ("ineligible", "unassessed") if not any(s == state for _,s in strata)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    clone = Path.cwd()
    g4 = clone / "exports/e003-g4"
    corpus_bytes = (clone / "exports/e003-g1/historical-corpus.json").read_bytes()
    assert sha(corpus_bytes) == PIN
    corpus = json.loads(corpus_bytes)
    postings = {r["posting_id"]: r for r in corpus["postings"]}
    pins = json.loads((clone / "exports/e003-g0/g0-baseline-manifest.json").read_bytes())["sha256"]
    assert all(sha((args.original / k).read_bytes()) == v for k,v in pins.items())
    args.out.mkdir(parents=True, exist_ok=True)
    report = {"corpus_sha256": PIN, "historical_pins_verified": len(pins), "live_api_calls": 0,
              "config": {"A": "G4 exact historical behavior", "B": "descriptive compensation, legacy review ordering",
                         "C": "descriptive compensation, professional ordering; no inferred or reviewed mappings supplied"},
              "discovery": {"unique_vacancies": len(postings),
                            "source_scoped_employer_ids": len({r["employer_id"] for r in postings.values()}),
                            "observations": sum(row["received"] for row in corpus["coverage"]),
                            "record_replays": sum(row["duplicates"] for row in corpus["coverage"]),
                            "coverage": dict(Counter(row["status"] for row in corpus["coverage"])),
                            "provider_counts": dict(Counter(item["provider"] for item in postings.values())),
                            "missing_description_blocks": sum(not blocks(r["source_fields"]) for r in postings.values()),
                            "missing_distinct_application_url": sum(not r["application_url"] for r in postings.values())},
              "profiles": {}}
    for subject in ("private", "neutral"):
        input_raw = (g4 / f"{subject}-g4-inputs.json").read_bytes()
        bundle = json.loads(input_raw)
        runs, receipts = {}, {}
        for label, settings in (
            ("A", {"historical_compensation": True}),
            ("B", {"rank_professionally": False}),
            ("C", {}),
        ):
            start = time.perf_counter()
            run = assess_corpus(corpus_bytes, bundle, **settings)
            elapsed = time.perf_counter() - start
            if label == "A":
                assert run == json.loads((g4 / f"{subject}-g4-assessment.json").read_bytes())
            audit_run(corpus_bytes, bundle, run, PIN)
            runs[label] = run
            encoded_run = encoded(run)
            out_file = args.out / f"{subject}-{label}.json"
            with out_file.open("xb") as stream:
                stream.write(encoded_run)
            receipts[label] = metrics(run, elapsed) | {"sha256": sha(encoded_run)}
        report["profiles"][subject] = {"inputs_sha256": sha(input_raw), "versions": bundle["versions"],
                                        "arms": receipts, "A_to_B": compare(runs["A"], runs["B"]),
                                        "B_to_C": compare(runs["B"], runs["C"])}
        if subject == "private":
            old_selected = {(r["source"],r["job_id"]) for line in
                            (args.original / "exports/E002-verified/opportunities.jsonl").read_bytes().splitlines()
                            for r in [json.loads(line)]}
            report["blinded_sample"] = samples(args.out, runs["C"], postings, old_selected)
    assert all(sha((args.original / k).read_bytes()) == v for k,v in pins.items())
    assert sha((clone / "exports/e003-g1/historical-corpus.json").read_bytes()) == PIN
    write_json(args.out / "g5-comparison.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
