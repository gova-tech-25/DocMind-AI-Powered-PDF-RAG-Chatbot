import json
from types import SimpleNamespace

import pytest

from app.research import cloud_generation as cloud


@pytest.mark.asyncio
async def test_disabled_uses_frozen_top_four_without_provider_calls(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Disabled cloud evaluation contacted a provider")

    monkeypatch.setattr(cloud, "get_provider_config", forbidden)
    result = await cloud.evaluate_case("H01")
    assert result["mode"] == "retrieval"
    assert [(item["file"], item["page"]) for item in result["sources"]] == [
        ("eval_handbook.pdf", 2), ("eval_handbook.pdf", 4),
        ("eval_handbook.pdf", 1), ("policy_supplement.pdf", 2),
    ]
    with pytest.raises(ValueError, match="Unknown frozen benchmark case"):
        await cloud.evaluate_case("visitor content", ("groq", "gemini"))


@pytest.mark.asyncio
@pytest.mark.parametrize(("primary", "gemini_verified", "expected", "calls"), [
    ("success", True, "groq", ["groq"]),
    ("timeout", True, "gemini", ["groq", "gemini"]),
    ("invalid_citation", True, "gemini", ["groq", "gemini"]),
    ("unlisted", True, "gemini", ["gemini"]),
    ("wrong_model", True, "gemini", ["gemini"]),
    ("abstention", True, "groq", ["groq"]),
    ("timeout", False, None, ["groq"]),
    ("both_timeout", True, None, ["groq", "gemini"]),
])
async def test_cloud_order_and_free_tier_gate(monkeypatch, primary, gemini_verified, expected, calls):
    attempts = []

    def configuration(provider):
        model = "unapproved" if primary == "wrong_model" and provider == "groq" else cloud.FREE_TIER_MODELS[provider]
        return SimpleNamespace(name=provider, model=model)

    async def metadata(config):
        return not (config.name == "groq" and primary == "unlisted")

    def adapter(provider, *, benchmark):
        assert benchmark
        return SimpleNamespace(model_name=provider)

    async def invoke(llm, prompt):
        name = llm.model_name
        attempts.append(name)
        if primary == "both_timeout" or (name == "groq" and primary == "timeout"):
            raise TimeoutError()
        if name == "groq" and primary == "invalid_citation":
            return json.dumps({"status": "answered", "excerpts": [{"source_id": "S99", "quote": "unknown"}]})
        if name == "groq" and primary == "abstention":
            return json.dumps({"status": "insufficient_evidence", "excerpts": []})
        _, evidence = cloud.frozen_case("H01")
        return json.dumps({"status": "answered", "excerpts": [{
            "source_id": "S1", "quote": evidence[0].text,
        }]})

    monkeypatch.setattr(cloud, "get_provider_config", configuration)
    monkeypatch.setattr(cloud, "_check_metadata", metadata)
    monkeypatch.setattr(cloud, "get_llm", adapter)
    monkeypatch.setattr(cloud, "_invoke_text", invoke)
    result = await cloud.evaluate_case("H01", ("gemini", "groq") if gemini_verified else ("groq",))
    assert attempts == calls
    assert result["provider"] == expected
    assert result["mode"] == ("generation" if expected else "retrieval")
    if primary == "abstention":
        assert result["status"] == "insufficient_evidence"
