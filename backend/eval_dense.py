"""Offline dense-retrieval evaluation using the real anonymous index and disposable stores.

Run with the pinned dev environment and approved cached model. See docs/dense-retrieval-baseline.md.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
import json
from math import log2
import os
from pathlib import Path
import platform
import secrets
from statistics import mean, median, quantiles
from tempfile import TemporaryDirectory
import textwrap
from time import perf_counter_ns
from uuid import uuid4


HERE = Path(__file__).resolve().parent
DATASET = HERE / "tests" / "rag_dense_dataset_v1.json"
SESSION = "/api/v1/session"
ORIGIN = "https://docmind-evaluation.test"


def metric_at(ranked, relevant, k):
    """Binary relevance. Deduplicate repeated IDs without shifting later ranks."""
    if not relevant:
        return None
    seen = set()
    gained = []
    for key in ranked[:k]:
        gained.append(int(key in relevant and key not in seen))
        seen.add(key)
    hits = sum(gained)
    ideal = sum(1 / log2(rank + 2) for rank in range(min(k, len(relevant))))
    return {
        "precision": hits / k,
        "recall": hits / len(relevant),
        "hit_rate": float(hits > 0),
        "mrr": next((1 / rank for rank, hit in enumerate(gained, 1) if hit), 0.0),
        "ndcg": sum(hit / log2(rank + 2) for rank, hit in enumerate(gained)) / ideal,
        "all_relevant": float(hits == len(relevant)),
    }


def resolve_labels(dataset, catalogue):
    """Resolve annotations against indexed text without using queries or ranked results."""
    families = defaultdict(set)
    labels = {}
    for case in dataset["cases"]:
        families[case["family"]].add(case["split"])
        matches = set()
        for label in case["relevance"]:
            candidates = [key for key, item in catalogue.items()
                          if item["document"] == label["document"] and item["page"] == label["page"]
                          and " ".join(label["anchor"].casefold().split())
                          in " ".join(item["text"].casefold().split())]
            if len(candidates) != 1:
                raise ValueError(f"{case['id']}: label mapped to {len(candidates)} chunks: {label}")
            matches.add(candidates[0])
        if case["id"] in labels or bool(matches) == (case["category"] == "unanswerable"):
            raise ValueError(f"Invalid question or labels: {case['id']}")
        labels[case["id"]] = sorted(matches)
    if any(len(splits) != 1 for splits in families.values()):
        raise ValueError("Related question family appears in more than one split.")
    return labels


def distribution(values):
    if not values:
        return None
    bounds = quantiles(values, n=20, method="inclusive") if len(values) > 1 else values * 19
    return dict(n=len(values), minimum=min(values), p05=bounds[0], median=median(values),
                p95=bounds[-1], maximum=max(values))


def summarize(cases, top_k):
    result = {}
    for split in ("calibration", "held_out"):
        partition = [case for case in cases if case["split"] == split]
        answerable = [case for case in partition if case["relevant"]]
        by_k = {}
        for k in map(str, top_k):
            scores = [case["by_k"][k]["quality"] for case in answerable]
            by_k[k] = {
                **{name: mean(row[name] for row in scores) for name in scores[0]},
                "lookup_latency_ms": distribution([trial["total_ms"] for case in partition
                    for trial in case["by_k"][k]["latency_trials"]]),
                "context_chars": distribution([case["by_k"][k]["context_chars"] for case in partition]),
                "duplicate_evidence_queries": sum(case["by_k"][k]["exact_duplicates"] > 0 for case in partition),
            }
        distances = {
            "relevant": distribution([hit["distance"] for case in answerable for hit in case["all_hits"]
                                      if hit["chunk"] in case["relevant"]]),
            "irrelevant": distribution([hit["distance"] for case in answerable for hit in case["all_hits"]
                                        if hit["chunk"] not in case["relevant"]]),
            "unanswerable_nearest": distribution([case["all_hits"][0]["distance"] for case in partition
                                                   if not case["relevant"]]),
        }
        result[split] = dict(questions=len(partition), answerable=len(answerable), by_k=by_k, distances=distances)
    return result


def supplement_pdf(pages):
    """Build the fixed synthetic companion from the dataset's authored paragraphs."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({
                NameObject("/F1"): DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
            })
        })
        lines = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                 for line in textwrap.wrap(text, width=82)]
        stream = DecodedStreamObject()
        stream.set_data(("BT /F1 10 Tf 12 TL 44 742 Td " + " T* ".join(f"({line}) Tj" for line in lines)
                         + " ET").encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


async def checked(client, method, route, status, **kwargs):
    response = await client.request(method, route, **kwargs)
    if response.status_code != status:
        raise RuntimeError(f"{method} evaluation request expected {status}, received {response.status_code}.")
    return response


async def provision(client, state, dataset):
    from app.ownership import OwnerType, _issue_owner
    from app.sessions.http import HTTPS_COOKIE

    created = await checked(client, "POST", SESSION, 201)
    client.headers["X-DocMind-CSRF"] = created.json()["csrf_token"]
    session = await state.anonymous_sessions.lookup_active(client.cookies.get(HTTPS_COOKIE))
    owner = _issue_owner(OwnerType.SESSION, session.owner_id, session.expires_at)
    documents, file_hashes = {}, {}
    for name, spec in dataset["fixtures"].items():
        payload = (HERE / spec["source"]).read_bytes() if "source" in spec else supplement_pdf(spec["pages"])
        file_hashes[name] = sha256(payload).hexdigest()
        uploaded = await checked(client, "POST", SESSION + "/documents/upload", 201,
                                 files={"file": (name, payload, "application/pdf")})
        identifier = uploaded.json()["id"]
        await checked(client, "POST", SESSION + f"/documents/{identifier}/index", 200)
        documents[name] = identifier
    created = await checked(client, "POST", SESSION + "/conversations", 201,
                            json={"title": "Offline dense baseline"})
    conversation = created.json()["id"]
    await checked(client, "PUT", SESSION + f"/conversations/{conversation}/documents", 200,
                  json={"document_ids": list(documents.values())})
    return owner, conversation, documents, file_hashes


def catalogue_for(index, owner, documents):
    collection = index._collection(index._scope(owner))
    payload = collection.get(include=["documents", "metadatas"])
    by_id, catalogue = {}, {}
    names = {identifier: name for name, identifier in documents.items()}
    model = index._model._client
    for chunk_id, text, meta in zip(payload["ids"], payload["documents"], payload["metadatas"], strict=True):
        name, page, ordinal = names[meta["document_id"]], meta["page"] + 1, meta["chunk"]
        key = f"{name}#p{page}:c{ordinal}"
        if key in catalogue:
            raise RuntimeError(f"Duplicate fixture key: {key}")
        token_count = len(model.tokenizer(text, truncation=False)["input_ids"])
        catalogue[key] = dict(document=name, page=page, ordinal=ordinal, text=text,
                              text_sha256=sha256(text.encode()).hexdigest(), embedding_tokens=token_count)
        by_id[chunk_id] = key
    return catalogue, by_id, model.max_seq_length


async def ranked(state, operation, conversation, snapshot, question, k, *, vector=None):
    index = state.session_index
    start = perf_counter_ns()
    if vector is None:
        async with state.resource_admission.embedding.claim(operation.owner.owner_id, operation.cancelled):
            await operation.checkpoint()
            vector = await index.embed_question(question)
    embedded = perf_counter_ns()
    owner = await operation.checkpoint()
    if await state.session_selections.snapshot(owner, conversation) != snapshot:
        raise RuntimeError("Selection changed during evaluation.")
    payload = await index.probe(operation, conversation, vector, limit=k, snapshot=snapshot)
    hits = await index.pdfs._io(index.rank, owner, snapshot, payload, limit=k)
    await operation.checkpoint()
    if await state.session_selections.snapshot(owner, conversation) != snapshot:
        raise RuntimeError("Selection changed during evaluation.")
    end = perf_counter_ns()
    return hits, vector, dict(embedding_ms=(embedded - start) / 1e6,
                              lookup_ms=(end - embedded) / 1e6, total_ms=(end - start) / 1e6)


def serialize_hits(hits, by_id):
    return [dict(chunk=by_id[hit.chunk_id], distance=hit.distance, rank=hit.rank) for hit in hits]


def stream_events(response):
    if not response.headers["content-type"].startswith("text/event-stream"):
        raise RuntimeError("Expected an SSE response from retrieval.")
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


async def verify_api(client, other, state, owner, conversation, documents, result, production_k, by_id):
    path = SESSION + f"/conversations/{conversation}"
    request = {"request_id": str(uuid4()), "question": result["question"], "mode": "retrieval"}
    response = await checked(client, "POST", path + "/query/stream", 200, json=request)
    events = stream_events(response)
    if [event["type"] for event in events] != ["start", "response", "complete"]:
        raise RuntimeError("SSE verification did not produce one complete retrieval response.")
    passages = events[1]["result"]["passages"]
    reference = result["by_k"][str(production_k)]["hits"]
    actual = [(by_id[hit["chunk_id"]], hit["distance"]) for hit in passages]
    if actual != [(hit["chunk"], hit["distance"]) for hit in reference]:
        raise RuntimeError("Production Top-K SSE passages differ from offline probe.")
    created = await checked(other, "POST", SESSION, 201)
    other.headers["X-DocMind-CSRF"] = created.json()["csrf_token"]
    foreign = await checked(other, "POST", path + "/query/stream", 200, json=request)
    denied = stream_events(foreign)
    if [event["type"] for event in denied] != ["start", "error"] or denied[-1]["code"] != "resource_not_found":
        raise RuntimeError("Foreign session did not receive the expected terminal SSE error.")
    # Exclude the original first hit so this check distinguishes filtered
    # retrieval from a coincidentally in-scope result.
    selected = next(identifier for identifier in documents.values() if identifier != passages[0]["document_id"])
    await checked(client, "PUT", path + "/documents", 200, json={"document_ids": [selected]})
    async with state.session_operations.register(owner) as operation:
        snapshot = await state.session_selections.snapshot(owner, conversation)
        hits, _, _ = await ranked(state, operation, conversation, snapshot, result["question"], production_k)
    if not hits or any(hit.document_id != selected for hit in hits):
        raise RuntimeError("Unselected document leaked into retrieval.")
    return {"sse_top_k_parity": True, "selected_document_isolation": True, "foreign_conversation_fenced": True}


async def evaluate(dataset, trials):
    import httpx
    from app.main import app
    from app.services.rag_service import build_evidence_context
    from app.sessions.query import TOP_K
    from app.sessions.vector_index import CONFIG, FINGERPRINT

    transport = httpx.ASGITransport(app=app)
    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client,
                httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as other):
        state = app.state
        owner, conversation, documents, fixture_hashes = await provision(client, state, dataset)
        catalogue, by_id, model_limit = catalogue_for(state.session_index, owner, documents)
        labels = resolve_labels(dataset, catalogue)
        ks = dataset["top_k"]
        if not TOP_K in ks or not max(ks) <= len(catalogue) <= 20:
            raise ValueError("Fixture corpus must cover every K within the production probe limit.")
        cases = []
        async with state.session_operations.register(owner) as operation:
            snapshot = await state.session_selections.snapshot(owner, conversation)
            await ranked(state, operation, conversation, snapshot, "Offline warmup", TOP_K)
            for ordinal, case in enumerate(dataset["cases"]):
                question = case["question"]
                relevant = set(labels[case["id"]])
                measured = {str(k): [] for k in ks}
                configs = {}
                for trial in range(trials):
                    offset = (ordinal + trial) % len(ks)
                    for k in ks[offset:] + ks[:offset]:
                        hits, vector, timing = await ranked(state, operation, conversation, snapshot, question, k)
                        measured[str(k)].append(timing)
                        ranking = serialize_hits(hits, by_id)
                        keys = [hit["chunk"] for hit in ranking]
                        if trial == 0:
                            normalized = {" ".join(hit.text.casefold().split()) for hit in hits}
                            configs[str(k)] = dict(hits=ranking, quality=metric_at(keys, relevant, k),
                                exact_duplicates=len(hits) - len(normalized),
                                context_chars=len(build_evidence_context(hits)),
                                missing_relevant=sorted(relevant - set(keys)), latency_trials=measured[str(k)])
                        elif ranking_signature(ranking) != ranking_signature(configs[str(k)]["hits"]):
                            raise RuntimeError(f"Unstable ranking outside exact distance ties for {case['id']} at {k}.")
                full, _, _ = await ranked(state, operation, conversation, snapshot, question,
                                          len(catalogue), vector=vector)
                if {hit.chunk_id for hit in full} != set(by_id):
                    raise RuntimeError("Full fixture probe did not return every selected chunk.")
                cases.append({**case, "relevant": sorted(relevant), "by_k": configs,
                              "all_hits": serialize_hits(full, by_id)})
        verification = await verify_api(client, other, state, owner, conversation, documents,
                                        cases[0], TOP_K, by_id)

    return {
        "dataset_version": dataset["version"], "dataset_sha256": sha256(DATASET.read_bytes()).hexdigest(),
        "fixture_sha256": fixture_hashes, "index_config": CONFIG, "index_fingerprint": FINGERPRINT,
        "execution": {"python": platform.python_version(), "platform": platform.platform(),
            "packages": {name: version(name) for name in ("chromadb", "pypdf", "torch", "transformers",
                "sentence-transformers", "langchain-huggingface", "langchain-text-splitters")},
            "device": "cpu", "omp_threads": os.environ["OMP_NUM_THREADS"], "mkl_threads": os.environ["MKL_NUM_THREADS"],
            "trials_per_question_per_k": trials, "production_k": TOP_K, "embedding_max_tokens": model_limit,
            "distance_metric": "squared_l2", "selection": "both synthetic fixture PDFs", "top_k": ks,
            "generation": "disabled", "token_budget_simulation": "none"},
        "verification": verification, "catalogue": catalogue, "cases": cases, "summary": summarize(cases, ks),
    }


def ranking_signature(hits):
    """Exact-distance ties have no production tie-breaker. Preserve raw order in evidence."""
    groups = defaultdict(list)
    for hit in hits:
        groups[hit["distance"]].append(hit["chunk"])
    return [(distance, sorted(keys)) for distance, keys in groups.items()]


def compare_runs(reference, repeat):
    """Check corpus, qrels and ranks across stores while ignoring equivalent exact ties."""
    fixed = ("dataset_version", "dataset_sha256", "fixture_sha256", "index_config", "index_fingerprint",
             "execution", "catalogue", "verification")
    if any(reference[field] != repeat[field] for field in fixed):
        raise ValueError("Reproduction configuration, chunk catalogue or verification differs.")
    catalogue = reference["catalogue"]
    comparisons, tied = 0, []
    for first, second in zip(reference["cases"], repeat["cases"], strict=True):
        if any(first[field] != second[field] for field in ("id", "question", "split", "relevance", "relevant")):
            raise ValueError("Reproduction questions or relevance labels differ.")
        relevant = set(first["relevant"])
        def equivalent(hits):
            return ranking_signature([
                {"chunk": (catalogue[hit["chunk"]]["text_sha256"], hit["chunk"] in relevant),
                 "distance": hit["distance"]} for hit in hits
            ])
        raw_rankings = [("all", first["all_hits"], second["all_hits"])]
        for k, row in first["by_k"].items():
            other = second["by_k"][k]
            if row["quality"] != other["quality"]:
                raise ValueError(f"Reproduction metrics differ for {first['id']} at K={k}.")
            raw_rankings.append((k, row["hits"], other["hits"]))
        for k, left, right in raw_rankings:
            comparisons += 1
            if left != right:
                if equivalent(left) != equivalent(right):
                    raise ValueError(f"Reproduction rankings differ for {first['id']} at K={k}.")
                tied.append({"case": first["id"], "k": k})
    return {"rankings_compared": comparisons, "equivalent_duplicate_ties": tied}


def evaluate_disposable(trials):
    dataset = json.loads(DATASET.read_bytes())
    original = Path.cwd()
    with TemporaryDirectory(prefix="docmind-dense-") as workspace:
        os.chdir(workspace)
        for name in ("uploads", "logs"):
            Path(name).mkdir()
        os.environ.update(SECRET_KEY=secrets.token_hex(32), ANONYMOUS_SESSION_DB_PATH=str(Path(workspace, "sessions", "db.sqlite3")),
            CHROMA_PERSIST_DIR=str(Path(workspace, "shared-chroma")), UPLOAD_DIR=str(Path(workspace, "uploads")),
            ANONYMOUS_PDF_ROOT=str(Path(workspace, "pdfs")), ANONYMOUS_SESSION_ALLOWED_ORIGINS=ORIGIN,
            ANONYMOUS_PDF_ENABLED="true", ANONYMOUS_INDEX_ENABLED="true", ANONYMOUS_CONVERSATIONS_ENABLED="true",
            ANONYMOUS_QUERY_ENABLED="true", ANONYMOUS_GENERATION_ENABLED="false", LLM_METADATA_PROBES="false",
            HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", ANONYMIZED_TELEMETRY="false", WEB_CONCURRENCY="1")
        os.environ.setdefault("OMP_NUM_THREADS", "2")
        os.environ.setdefault("MKL_NUM_THREADS", "2")
        try:
            return asyncio.run(evaluate(dataset, trials))
        finally:
            os.chdir(original)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path, help="Write a new JSON evidence file")
    action.add_argument("--compare", type=Path, nargs=2, metavar=("REFERENCE", "REPEAT"),
                        help="Verify two independent runs, excluding latency samples")
    parser.add_argument("--trials", type=int, choices=range(1, 6), default=2)
    args = parser.parse_args()
    if args.compare:
        print(json.dumps(compare_runs(*(json.loads(path.read_bytes()) for path in args.compare)), indent=2))
        return
    output = args.out.resolve()
    if output.exists():
        parser.error("Output already exists. Choose a new evidence path.")
    result = evaluate_disposable(args.trials)
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
