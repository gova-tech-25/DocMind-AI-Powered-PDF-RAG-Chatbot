"""Measure real offline Chroma candidate-probe costs for the R5.3 study."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import textwrap
from time import perf_counter_ns

from eval_dedup import Passage, probe_profile
from eval_dense import (DATASET as R51_DATASET, ORIGIN, SESSION, catalogue_for, checked,
                        distribution, provision, ranked, verify_api)
from eval_threshold import DATASET as R52_DATASET

PROFILES = ("baseline", "page_containment_refill", "cross_location_exact_top8", "cross_location_exact_refill")


async def verify_narrowed_refill(client, state, owner, conversation, documents, mapping):
    selected = documents["policy_supplement.pdf"]
    await checked(client, "PUT", SESSION + f"/conversations/{conversation}/documents", 200,
                  json={"document_ids": [selected]})
    calls = []
    vector = None
    async with state.session_operations.register(owner) as operation:
        snapshot = await state.session_selections.snapshot(owner, conversation)

        async def probe(limit):
            nonlocal vector
            hits, vector, _ = await ranked(state, operation, conversation, snapshot,
                "Who do I tell if an elevator stops working?", limit, vector=vector)
            if not hits or any(hit.document_id != selected for hit in hits):
                raise RuntimeError("Probe returned a passage outside the selected companion PDF.")
            calls.append({"limit": limit, "hits": len(hits)})
            return [Passage(mapping[hit.chunk_id], hit.filename, hit.page, hit.text) for hit in hits]

        kept, suppressed, limits = await probe_profile(probe, "cross_location_exact_refill")
    if limits != [4, 8] or len(kept) != 4 or not suppressed:
        raise RuntimeError("Fixture did not exercise the complete bounded refill path.")
    return {"selected_document_isolation_on_both_probes": True, "queries": calls, "retained": len(kept),
            "suppressed": [[drop.key, keep.key] for drop, keep in suppressed]}


async def benchmark(dataset, *, refill_only=False):
    import httpx
    from app.main import app
    from app.sessions.query import TOP_K

    assert TOP_K == 4
    transport = httpx.ASGITransport(app=app)
    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client,
                httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as other):
        state = app.state
        owner, conversation, documents, hashes = await provision(client, state, dataset)
        catalogue, mapping, _ = catalogue_for(state.session_index, owner, documents)
        if refill_only:
            return await verify_narrowed_refill(client, state, owner, conversation, documents, mapping)
        if all("source" not in row for row in dataset["fixtures"].values()):
            for item in catalogue.values():
                page = dataset["fixtures"][item["document"]]["pages"][item["page"] - 1]
                if item["text"] != "\n".join(textwrap.wrap(page, width=82)):
                    raise RuntimeError("The live extracted text differs from the offline context measurement.")
        rows = []
        async with state.session_operations.register(owner) as operation:
            snapshot = await state.session_selections.snapshot(owner, conversation)
            await ranked(state, operation, conversation, snapshot, "Offline warmup", TOP_K)
            parity = None
            for i, case in enumerate(dataset["cases"]):
                question = case["question"]
                for profile in PROFILES[i % len(PROFILES):] + PROFILES[:i % len(PROFILES)]:
                    vector = None
                    raw = []
                    stages = []

                    async def probe(limit):
                        nonlocal vector
                        hits, vector, timing = await ranked(state, operation, conversation, snapshot,
                                                           question, limit, vector=vector)
                        stages.append(timing["lookup_ms"])
                        raw.append([{"chunk": mapping[hit.chunk_id], "distance": hit.distance} for hit in hits])
                        return [Passage(mapping[hit.chunk_id], hit.filename, hit.page, hit.text) for hit in hits]

                    start = perf_counter_ns()
                    kept, dropped, limits = await probe_profile(probe, profile)
                    total = (perf_counter_ns() - start) / 1e6
                    if parity is None and profile == "baseline":
                        parity = {"question": question, "by_k": {str(TOP_K): {"hits": raw[0]}}}
                    rows.append({"case": case["id"], "split": case["split"], "profile": profile,
                                 "total_ms": total, "lookup_ms": sum(stages), "query_limits": limits,
                                 "accepted": len(kept), "duplicates_suppressed": len(dropped)})
        verified = await verify_api(client, other, state, owner, conversation, documents, parity, TOP_K, mapping)

    return {"fixtures": hashes, "verification": verified,
            "profiles": {profile: {"total_ms": distribution([r["total_ms"] for r in rows if r["profile"] == profile]),
                "lookup_ms": distribution([r["lookup_ms"] for r in rows if r["profile"] == profile]),
                "extra_probes": sum(len(r["query_limits"]) > 1 for r in rows if r["profile"] == profile)}
                for profile in PROFILES}, "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", choices=("r51", "r52-calibration", "r52-held-out"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--verify-refill-only", action="store_true", help="Verify both probes on a narrowed R5.1 selection")
    args = parser.parse_args()
    if args.verify_refill_only and args.corpus != "r51":
        parser.error("The narrowed-refill fixture uses the R5.1 corpus.")
    output = args.out.resolve()
    if output.exists():
        parser.error("Choose a new output file.")
    if args.corpus == "r51":
        data = json.loads(R51_DATASET.read_bytes())
    else:
        name = {"r52-calibration": "calibration", "r52-held-out": "held_out"}[args.corpus]
        data = json.loads(R52_DATASET.read_bytes())["splits"][name]
        data = {**data, "cases": [{**case, "split": name} for case in data["cases"]]}

    original = Path.cwd()
    with TemporaryDirectory(prefix="docmind-dedup-") as work:
        os.chdir(work)
        for name in ("uploads", "logs"):
            Path(name).mkdir()
        os.environ.update(SECRET_KEY=secrets.token_hex(32), ANONYMOUS_SESSION_DB_PATH=str(Path(work, "sessions", "db.sqlite3")),
            CHROMA_PERSIST_DIR=str(Path(work, "shared-chroma")), UPLOAD_DIR=str(Path(work, "uploads")),
            ANONYMOUS_PDF_ROOT=str(Path(work, "pdfs")), ANONYMOUS_SESSION_ALLOWED_ORIGINS=ORIGIN,
            ANONYMOUS_PDF_ENABLED="true", ANONYMOUS_INDEX_ENABLED="true", ANONYMOUS_CONVERSATIONS_ENABLED="true",
            ANONYMOUS_QUERY_ENABLED="true", ANONYMOUS_GENERATION_ENABLED="false", LLM_METADATA_PROBES="false",
            HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", ANONYMIZED_TELEMETRY="false", WEB_CONCURRENCY="1",
            OMP_NUM_THREADS="2", MKL_NUM_THREADS="2")
        try:
            result = asyncio.run(benchmark(data, refill_only=args.verify_refill_only))
        finally:
            os.chdir(original)
    with output.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(result, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
