"""Opt-in CLI for one frozen R5.1 case. It has no visitor or database inputs."""

import argparse
import asyncio
from hashlib import sha256
from io import BytesIO
import json
import sys

import httpx
from pypdf import PdfReader

from app.research.benchmark_catalog import DENSE, FROZEN, ROOT, dataset_manifest
from app.services.grounded_answer import validate_selected_answer
from app.services.llm_service import _invoke_text, get_llm, prepare_selected_answer
from app.services.provider_config import ProviderUnavailable, _check_metadata, get_provider_config
from app.services.rag_service import Evidence, get_splitter
from eval_dense import supplement_pdf

# Public free-tier listings are model-specific. The CLI flag confirms the
# account/project behind the configured key was checked for this run.
FREE_TIER_MODELS = {"groq": "openai/gpt-oss-120b", "gemini": "gemini-3.5-flash-lite"}


def frozen_case(case_id):
    dataset_manifest("grounding-r55")
    dataset = json.loads((ROOT / DENSE).read_bytes())
    frozen = json.loads((ROOT / FROZEN).read_bytes())
    case = next((row for row in dataset["cases"] if row["id"] == case_id), None)
    if case is None:
        raise ValueError("Unknown frozen benchmark case")

    hits = frozen["case_map"][case_id]["top_k"]["4"]["hits"]
    readers = {}
    evidence = []
    splitter = get_splitter()
    for rank, (key, distance) in enumerate(hits, 1):
        item = frozen["catalogue"][key]
        name, page = item["document"], item["page"]
        if name not in readers:
            fixture = dataset["fixtures"][name]
            payload = (ROOT / fixture["source"]).read_bytes() if "source" in fixture else supplement_pdf(fixture["pages"])
            if sha256(payload).hexdigest() != frozen["fixture_sha256"][name]:
                raise ValueError("Frozen PDF fixture integrity check failed")
            readers[name] = PdfReader(BytesIO(payload))
        passage = next((text for text in splitter.split_text(readers[name].pages[page - 1].extract_text().strip())
                        if sha256(text.encode()).hexdigest() == item["text_sha256"]), None)
        if passage is None:
            raise ValueError("Frozen evidence integrity check failed")
        evidence.append(Evidence(f"S{rank}", key, name, name, page, passage, rank, distance))
    return case["question"], evidence


async def evaluate_case(case_id, verified_free_tier=()):
    question, evidence = frozen_case(case_id)
    for provider, model in FREE_TIER_MODELS.items():
        if provider not in verified_free_tier:
            continue
        try:
            stage = "configuration"
            config = get_provider_config(provider)
            if config.model.removeprefix("models/") != model:
                continue
            stage = "metadata"
            async with asyncio.timeout(3):
                if not await _check_metadata(config):
                    print(f"[{case_id}] {provider}: Metadata check failed", file=sys.stderr)
                    continue
            stage = "preparation"
            prepared = prepare_selected_answer(question, [], evidence, get_llm(provider, benchmark=True))
            stage = "generation"
            async with asyncio.timeout(20):
                raw = await _invoke_text(prepared.llm, prepared.prompt)
            stage = "validation"
            answer = validate_selected_answer(raw, prepared.evidence)
        except (ProviderUnavailable, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, AttributeError) as exc:
            print(f"[{case_id}] {provider}: {type(exc).__name__} during {stage}", file=sys.stderr)
            continue
        return {"case": case_id, "mode": "generation", "provider": provider, "model": model,
                "status": answer.status, "answer": answer.text,
                "sources": [source.model_dump() for source in answer.sources]}
    return {"case": case_id, "mode": "retrieval", "provider": None,
            "sources": [item.citation().model_dump() for item in evidence]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_id", help="R5.1 frozen case ID")
    parser.add_argument("--verified-free-tier", action="append", choices=tuple(FREE_TIER_MODELS), default=[],
                        help="Confirm the key's account or project is on the Free tier with quota for this model")
    args = parser.parse_args()
    try:
        result = asyncio.run(evaluate_case(args.case_id, args.verified_free_tier))
    except (OSError, ValueError):
        parser.exit(2, "Frozen benchmark case or configuration unavailable.\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
