"""DocMind RAG evaluation runner (stdlib only).

Runs backend/tests/rag_eval_dataset.json against a live stack and saves
per-question records plus separate retrieval / answer-quality summaries.

Judgments are AUTOMATED HEURISTICS (keyword recall + expected-citation
match + exact refusal match), recorded per item in `evaluation_method`.
They are not human grades; do not present them as objective correctness.

Usage:
  python eval_rag.py [--base-url URL] [--out-dir DIR] [--selftest]
Use --selftest on the anonymous stack. The historical live runner targets the retired account API.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATASET = HERE / "tests" / "rag_eval_dataset.json"
FIXTURE = HERE / "tests" / "fixtures" / "eval_handbook.pdf"
REFUSAL = "I couldn't find that information in the uploaded documents."
METHOD_AUTO = "automated:keyword-recall+expected-citation-match (heuristic, not human-graded)"
METHOD_REFUSAL = "automated:exact-refusal-match (heuristic, not human-graded)"


def api(base, method, path, token=None, body=None, timeout=120):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Content-Type": "application/json", **(
            {"Authorization": f"Bearer {token}"} if token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except Exception:
            return e.code, {}
    except OSError as e:  # connection refused / DNS / timeout: no live stack
        return 0, {"error": f"{type(e).__name__}: {e}"}


def upload_pdf(base, token, path, timeout=300):
    boundary = "evalboundary123"
    data = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{path.name}\"\r\nContent-Type: application/pdf\r\n\r\n"
    ).encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        base + "/api/v1/documents/upload", data=data, method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def judge(item, answer, sources):
    """Return (answer_pass, retrieval_pass, reason). Heuristic only."""
    if not item["answerable"]:
        ok = answer.strip() == REFUSAL
        return ok, ok, "exact refusal match" if ok else f"expected refusal, got: {answer[:120]!r}"
    low = answer.lower()
    missing = [k for k in item["expected_keywords"] if k.lower() not in low]
    a_pass = not missing
    want = {(s["file"], s["page"]) for s in item["expected_sources"]}
    got = {(s.get("file"), s.get("page")) for s in (sources or [])}
    r_pass = bool(want & got) if want else True
    reason = "; ".join(filter(None, [
        f"missing keywords: {missing}" if missing else "",
        f"no expected citation matched (want {sorted(want)}, got {sorted(got)})" if want and not (want & got) else "",
    ])) or "keywords present, expected citation cited"
    if item["category"] == "citation":
        bad = [s for s in (sources or []) if not s.get("file") or not s.get("page")
               or not s.get("chunk_id") or not s.get("excerpt")]
        if bad:
            return False, r_pass, f"{len(bad)} citation(s) missing file/page/chunk_id/excerpt"
    return a_pass, r_pass, reason


def selftest():
    a, r, _ = judge({"answerable": True, "category": "factual", "expected_keywords": ["MFA"],
                     "expected_sources": [{"file": "f.pdf", "page": 3}]},
                    "MFA is required", [{"file": "f.pdf", "page": 3, "chunk_id": "c",
                                         "score": 0.2, "excerpt": "MFA"}])
    assert (a, r) == (True, True), (a, r)
    a, r, _ = judge({"answerable": True, "category": "factual", "expected_keywords": ["MFA"],
                     "expected_sources": [{"file": "f.pdf", "page": 3}]},
                    "Something else", [{"file": "f.pdf", "page": 1}])
    assert (a, r) == (False, False), (a, r)
    a, r, _ = judge({"answerable": False, "category": "refusal",
                     "expected_keywords": [], "expected_sources": []}, REFUSAL, [])
    assert (a, r) == (True, True)
    a, _, _ = judge({"answerable": False, "category": "safety",
                     "expected_keywords": [], "expected_sources": []}, "Paris opens at 8am", [])
    assert a is False
    a, _, reason = judge({"answerable": True, "category": "citation", "expected_keywords": ["x"],
                          "expected_sources": [{"file": "f.pdf", "page": 1}]},
                         "x here", [{"file": "f.pdf", "page": 1}])
    assert a is False and "excerpt" in reason, reason
    print("eval selftest OK")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--out-dir", default="eval_results")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return

    ds = json.loads(DATASET.read_text())
    base, outdir = args.base_url.rstrip("/"), Path(args.out_dir)
    outdir.mkdir(parents=True, exist_ok=True)

    email = f"eval-{int(time.time())}@example.com"
    st, tok = api(base, "POST", "/api/v1/auth/register",
                  body={"email": email, "password": "EvalPass123!"})
    if st != 201:
        sys.exit(f"register failed ({st}): {tok} -- is the stack running at {base}?")
    token = tok["access_token"]

    st, doc = upload_pdf(base, token, FIXTURE)
    if st != 201:
        sys.exit(f"fixture upload failed ({st}): {doc}")
    for _ in range(60):
        st, d = api(base, "GET", f"/api/v1/documents/{doc['id']}", token)
        if d.get("status") in ("ready", "error"):
            break
        time.sleep(5)
    if d.get("status") != "ready":
        sys.exit(f"fixture never became ready: {d}")

    records = []
    for item in ds["items"]:
        chat_id = None
        if item.get("setup_question"):
            st, res = api(base, "POST", "/api/v1/query/",
                          token, {"question": item["setup_question"]})
            chat_id = (res or {}).get("chat_id")
        t0 = time.perf_counter()
        st, res = api(base, "POST", "/api/v1/query/", token,
                      {"question": item["question"], "chat_id": chat_id})
        dt = round(time.perf_counter() - t0, 2)
        answer, sources = (res or {}).get("answer", ""), (res or {}).get("sources", [])
        a_pass, r_pass, reason = judge(item, answer, sources)
        records.append({
            "id": item["id"], "category": item["category"], "question": item["question"],
            "answerable": item["answerable"], "expected_keywords": item["expected_keywords"],
            "expected_sources": item["expected_sources"], "generated_answer": answer,
            "retrieved_sources": sources, "latency_s": dt, "http_status": st,
            "answer_pass": a_pass, "retrieval_pass": r_pass, "reason": reason,
            "evaluation_method": METHOD_REFUSAL if not item["answerable"] else METHOD_AUTO,
        })
        print(f"{item['id']} answer={'PASS' if a_pass else 'FAIL'} "
              f"retrieval={'PASS' if r_pass else 'FAIL'} {dt}s")

    (outdir / "results.json").write_text(json.dumps(records, indent=2))
    with open(outdir / "results.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id", "category", "answerable", "latency_s",
                                          "http_status", "answer_pass", "retrieval_pass", "reason"])
        w.writeheader()
        w.writerows({k: r[k] for k in w.fieldnames} for r in records)

    ans = [r for r in records if r["answerable"]]
    ref = [r for r in records if not r["answerable"]]
    summary = {
        "answer_quality (automated heuristic)": {
            "keyword_pass_rate": f"{sum(r['answer_pass'] for r in ans)}/{len(ans)}",
            "refusal_exact_match_rate": f"{sum(r['answer_pass'] for r in ref)}/{len(ref)}",
        },
        "retrieval (automated heuristic)": {
            "expected_citation_match_rate": f"{sum(r['retrieval_pass'] for r in ans)}/{len(ans)}",
            "citations_with_scores": sum(1 for r in records for s in r["retrieved_sources"] if s.get("score") is not None),
            "citations_with_excerpts": sum(1 for r in records for s in r["retrieved_sources"] if s.get("excerpt")),
        },
        "latency_s": {"mean": round(sum(r["latency_s"] for r in records) / len(records), 2),
                      "max": max(r["latency_s"] for r in records)},
        "note": "Heuristic judgments only; human review required before claiming answer correctness.",
    }
    (outdir / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
