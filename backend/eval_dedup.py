"""Offline evidence-deduplication study against the sealed R5.1 and R5.2 rankings."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from statistics import mean, median
import textwrap

from eval_dense import HERE, metric_at


FINAL_K = 4
MAX_CANDIDATES = 8
# Cross-source profiles are diagnostic controls. They drop provenance and
# cannot qualify for an implementation that emits one location per passage.
PROFILES = {
    "baseline": ("keep", "none"),
    "page_exact_refill": ("page_exact", "adaptive"),
    "page_containment_refill": ("page_containment", "adaptive"),
    "cross_location_exact": ("cross_exact", "none"),
    "cross_location_exact_top8": ("cross_exact", "single"),
    "cross_location_exact_refill": ("cross_exact", "adaptive"),
}


@dataclass(frozen=True)
class Passage:
    key: str
    document: str
    page: int
    text: str


def literal_contains(whole, part):
    """Match whole text or complete tokens, preserving case, spacing and punctuation."""
    if whole == part:
        return True
    return re.search(r"(?<!\w)" + re.escape(part) + r"(?!\w)", whole) is not None


def redundant(candidate, kept, rule):
    if rule == "keep":
        return False
    if rule == "cross_exact":
        return candidate.text == kept.text
    if (candidate.document, candidate.page) != (kept.document, kept.page):
        return False
    return (literal_contains(kept.text, candidate.text) if rule == "page_containment"
            else candidate.text == kept.text)


def compact(passages, rule):
    """Keep original passages and citation keys. Report each suppressed key."""
    if len(passages) > MAX_CANDIDATES:
        raise ValueError("Candidate cap exceeded.")
    kept, suppressed = [], []
    for candidate in passages:
        duplicate = next((item for item in kept if redundant(candidate, item, rule)), None)
        if duplicate is not None:
            suppressed.append((candidate, duplicate))
        else:
            kept.append(candidate)
            if len(kept) == FINAL_K:
                break
    return kept, suppressed


def refill_order(initial, expanded):
    """Retain the first probe's ordering and add at most four previously unseen candidates."""
    if len(initial) > FINAL_K or len(expanded) > MAX_CANDIDATES:
        raise ValueError("Probe cap exceeded.")
    seen = {item.key for item in initial}
    merged = list(initial)
    for item in expanded:
        if item.key not in seen:
            seen.add(item.key)
            merged.append(item)
            if len(merged) == MAX_CANDIDATES:
                break
    return merged


def simulate(initial, expanded, profile):
    rule, fetch = PROFILES[profile]
    if fetch == "single":
        final, suppressed = compact(expanded, rule)
        return final, suppressed, [MAX_CANDIDATES]
    final, suppressed = compact(initial, rule)
    if fetch == "adaptive" and suppressed and len(final) < FINAL_K:
        final, suppressed = compact(refill_order(initial, expanded), rule)
        return final, suppressed, [FINAL_K, MAX_CANDIDATES]
    return final, suppressed, [FINAL_K]


async def probe_profile(probe, profile):
    """Use the caller's authorized probe, propagate cancellation, and refill at most once."""
    rule, fetch = PROFILES[profile]
    if fetch == "single":
        final, suppressed = compact(await probe(MAX_CANDIDATES), rule)
        return final, suppressed, [MAX_CANDIDATES]
    initial = await probe(FINAL_K)
    final, suppressed = compact(initial, rule)
    if fetch == "adaptive" and suppressed and len(final) < FINAL_K:
        expanded = await probe(MAX_CANDIDATES)
        return simulate(initial, expanded, profile)
    return final, suppressed, [FINAL_K]


def normalized(text):
    return " ".join(text.split())


def formatted_chars(passages):
    """Reproduce the production evidence serialization for fixture measurements."""
    return len("\n\n".join(
        f"Source ID: S{i}\nDocument: {json.dumps(item.document, ensure_ascii=False)}\n"
        f"Page: {item.page}\nContent: {json.dumps(item.text, ensure_ascii=False)}"
        for i, item in enumerate(passages, 1)))


def positive_facts(annotations, catalogue):
    # Identical spans on the duplicate facilities pages are one supporting fact.
    groups = {}
    for label in annotations:
        cue = normalized(label["anchor"])
        matches = {key for key, item in catalogue.items() if item.document == label["document"]
                   and item.page == label["page"] and cue in normalized(item.text)}
        if not matches:
            raise ValueError(f"Frozen anchor did not resolve: {label}")
        groups.setdefault(cue, set()).update(matches)
    return list(groups.values())


def labelled_cases(r51, r52, r52_dataset, partition):
    historical = {key: Passage(key, row["document"], row["page"], row["text"])
                  for key, row in r51["catalogue"].items()}
    for row in r51["cases"]:
        if row["split"] == partition:
            yield ("R5.1", row["id"], historical, row["by_k"]["4"]["hits"], row["by_k"]["8"]["hits"],
                   set(row["relevant"]), positive_facts(row["relevance"], historical))
    fixtures = r52_dataset["splits"][partition]["fixtures"]
    assert r52["split"] == partition
    for row in r52["cases"]:
        catalogue = {}
        for hit in row["all_hits"]:
            doc, locator = hit["chunk"].split("#p")
            page = int(locator.split(":")[0])
            text = "\n".join(textwrap.wrap(fixtures[doc]["pages"][page - 1], width=82))
            catalogue[hit["chunk"]] = Passage(hit["chunk"], doc, page, text)
        if len({(item.document, item.page) for item in catalogue.values()}) != len(catalogue):
            raise ValueError("R5.2 source text mapping requires one chunk per page.")
        groups = [set(items) for items in row["groups"]]
        yield ("R5.2", row["id"], catalogue, row["top_four"], row["all_hits"][:MAX_CANDIDATES],
               set().union(*groups), groups)


def overlap_chars(a, b):
    """Largest literal suffix/prefix overlap for consecutive chunks on one page."""
    if (a.document, a.page) != (b.document, b.page):
        return 0
    return next((size for size in range(min(len(a.text), len(b.text)), 0, -1)
                 if a.text.endswith(b.text[:size])), 0)


def observe_corpus(r51, r52_dataset, partition):
    catalogue = {key: Passage(key, row["document"], row["page"], row["text"])
                 for key, row in r51["catalogue"].items()}
    pages = [(document, page, text) for document, entry in r52_dataset["splits"][partition]["fixtures"].items()
             for page, text in enumerate(entry["pages"], 1)]
    groups = [
        {"corpus": "R5.1", "passages": [(item.document, item.page, item.text) for item in catalogue.values()]},
        {"corpus": "R5.2", "passages": pages},
    ]
    evidence = []
    for source in groups:
        same = {}
        for document, page, text in source["passages"]:
            same.setdefault(text, []).append([document, page])
        evidence.extend({"corpus": source["corpus"], "identical_locations": locations}
                        for locations in same.values() if len(locations) > 1)
    rows = sorted(r51["catalogue"].items(), key=lambda item: (item[1]["document"], item[1]["ordinal"]))
    overlaps = [{"first": first[0], "second": second[0], "literal_overlap_chars": overlap_chars(
                    catalogue[first[0]], catalogue[second[0]])}
                for first, second in zip(rows, rows[1:]) if first[1]["document"] == second[1]["document"]
                and first[1]["page"] == second[1]["page"]]
    return {"exact_repeats": evidence, "same_page_consecutive_chunks": overlaps}


def compare_partition(r51, r52, dataset, partition, profiles=tuple(PROFILES)):
    records = []
    for corpus, key, catalogue, raw4, raw8, gold, facts in labelled_cases(r51, r52, dataset, partition):
        initial, expanded = ([catalogue[hit["chunk"]] for hit in hits] for hits in (raw4, raw8))
        baseline_ids = {item.key for item in initial}
        original_facts = {i for i, group in enumerate(facts) if group & baseline_ids}
        for profile in profiles:
            final, suppressed, query_limits = simulate(initial, expanded, profile)
            final_ids = [item.key for item in final]
            final_set = set(final_ids)
            kept_facts = {i for i, group in enumerate(facts) if group & final_set}
            lost_locations = sorted({(drop.document, drop.page) for drop, keep in suppressed
                                     if (drop.document, drop.page) != (keep.document, keep.page)})
            records.append({
                "corpus": corpus, "case": key, "profile": profile, "ranked": final_ids,
                "metrics": metric_at(final_ids, gold, FINAL_K), "supporting_facts": len(kept_facts),
                "missing_previously_retained_facts": sorted(original_facts - kept_facts),
                "missing_previously_retained_relevant_chunks": sorted((baseline_ids & gold) - final_set),
                "context_chars": formatted_chars(final), "query_limits": query_limits,
                "duplicate_evidence": len({item.text for item in final}) < len(final),
                "suppressed": [[drop.key, keep.key] for drop, keep in suppressed],
                "suppressed_distinct_locations": lost_locations,
            })
    return records


def summarize(records):
    labelled = [row["metrics"] for row in records if row["metrics"] is not None]
    summary = {metric: mean(row[metric] for row in labelled)
               for metric in ("precision", "recall", "hit_rate", "mrr", "ndcg")}
    return summary | {
        "questions": len(records),
        "duplicate_questions": sum(row["duplicate_evidence"] for row in records),
        "unique_supporting_facts_retained": sum(row["supporting_facts"] for row in records),
        "questions_losing_relevant_chunks": [row["case"] for row in records
                                             if row["missing_previously_retained_relevant_chunks"]],
        "questions_losing_facts": [row["case"] for row in records if row["missing_previously_retained_facts"]],
        "questions_with_suppressed_distinct_locations": [row["case"] for row in records
                                                          if row["suppressed_distinct_locations"]],
        "median_context_chars": median(row["context_chars"] for row in records),
        "mean_context_chars": mean(row["context_chars"] for row in records),
        "mean_requested_candidates": mean(sum(row["query_limits"]) for row in records),
        "extra_probe_questions": sum(len(row["query_limits"]) > 1 for row in records),
    }


def evaluate_partitions(r51, r52, dataset, partition, profiles=tuple(PROFILES)):
    records = compare_partition(r51, r52, dataset, partition, profiles)
    return {"partition": partition, "corpus_audit": observe_corpus(r51, dataset, partition),
        "profiles": {profile: {corpus: summarize([row for row in records
            if row["profile"] == profile and row["corpus"] == corpus]) for corpus in ("R5.1", "R5.2")}
            for profile in profiles}, "records": records}


def choose_calibration(calibration):
    if calibration["partition"] != "calibration":
        raise ValueError("Strategy selection uses calibration only.")
    rows = calibration["profiles"]
    baseline = rows["baseline"]
    eligible = []
    for profile, datasets in rows.items():
        if profile == "baseline":
            continue
        improves = any(row["duplicate_questions"] < baseline[corpus]["duplicate_questions"]
                       or row["mean_context_chars"] < baseline[corpus]["mean_context_chars"]
                       for corpus, row in datasets.items())
        safe = all(not any(row[key] for key in ("questions_losing_relevant_chunks", "questions_losing_facts",
                                               "questions_with_suppressed_distinct_locations"))
                   and row["recall"] >= baseline[corpus]["recall"]
                   and row["mean_context_chars"] <= baseline[corpus]["mean_context_chars"]
                   for corpus, row in datasets.items())
        if improves and safe:
            eligible.append(profile)
    best = min(eligible, key=lambda name: (
        sum(row["mean_requested_candidates"] for row in rows[name].values()), name), default="baseline")
    return {"partition": "calibration", "selected": best, "eligible": eligible}


def read(path):
    return json.loads(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--partition", choices=("calibration", "held_out"), required=True)
    parser.add_argument("--r51", type=Path, required=True)
    parser.add_argument("--r52", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--frozen", type=Path)
    args = parser.parse_args()
    dataset_path = HERE / "tests" / "rag_threshold_dataset_v1.json"
    r51, r52, dataset = read(args.r51), read(args.r52), read(dataset_path)
    if sha256(dataset_path.read_bytes()).hexdigest() != r52["dataset_sha256"]:
        raise ValueError("R5.2 fixture seal differs.")
    result = evaluate_partitions(r51, r52, dataset, args.partition)
    if args.partition == "calibration":
        result["selection"] = choose_calibration(result)
    else:
        if args.frozen is None:
            parser.error("Held-out analysis requires a frozen calibration file.")
        frozen = read(args.frozen)
        selection = frozen["selection"]
        if frozen["partition"] != "calibration" or selection != choose_calibration(frozen):
            raise ValueError("Frozen calibration decision failed validation.")
        result["selection"] = selection
        result["frozen_sha256"] = sha256(args.frozen.read_bytes()).hexdigest()
    result["source_sha256"] = {path.name: sha256(path.read_bytes()).hexdigest()
                               for path in (args.r51, args.r52)}
    with args.out.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
