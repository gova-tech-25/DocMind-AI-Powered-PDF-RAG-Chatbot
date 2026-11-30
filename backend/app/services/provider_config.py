"""Provider settings and short, cached metadata checks for readiness."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import quote, urlsplit

import httpx

from app.config import get_settings


class ProviderUnavailable(RuntimeError):
    """Safe provider error that can be returned to a client."""


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    model: str
    credential: str | None = field(default=None, repr=False)
    endpoint: str | None = None
    inference_provider: str | None = None


def get_provider_config(provider: str | None = None) -> ProviderConfig:
    settings = get_settings()
    name = (provider if provider is not None else settings.llm_provider).strip().lower()
    if name not in {"gemini", "groq", "ollama", "huggingface"}:
        raise ProviderUnavailable("The selected LLM provider is unsupported.")

    model = (getattr(settings, f"{name}_model") or "").strip()
    if not model:
        raise ProviderUnavailable(f"Set {name.upper()}_MODEL for the selected LLM provider.")

    if name == "ollama":
        endpoint = settings.ollama_base_url.rstrip("/")
        try:
            url = urlsplit(endpoint)
            port = url.port
            if url.scheme in {"http", "https"} and url.hostname and not (
                url.username or url.password or url.query or url.fragment
            ) and port != 0:
                return ProviderConfig(name, model, endpoint=endpoint)
        except ValueError:
            pass
        raise ProviderUnavailable("Set OLLAMA_BASE_URL to a valid HTTP or HTTPS address.")

    credential_var = "huggingface_api_token" if name == "huggingface" else f"{name}_api_key"
    credential = (getattr(settings, credential_var) or "").strip()
    if not credential:
        raise ProviderUnavailable(f"Set {credential_var.upper()} for the selected LLM provider.")

    inference_provider = None
    if name == "huggingface":
        inference_provider = (settings.huggingface_inference_provider or "").strip()
        if not inference_provider or inference_provider.lower() == "auto":
            raise ProviderUnavailable("Set HUGGINGFACE_INFERENCE_PROVIDER to an explicit provider.")
    return ProviderConfig(name, model, credential, inference_provider=inference_provider)


async def _check_metadata(config: ProviderConfig) -> bool:
    async with httpx.AsyncClient(timeout=2.0) as client:
        if config.name == "ollama":
            response = await client.get(f"{config.endpoint}/api/tags")
            response.raise_for_status()
            model = config.model if ":" in config.model.rsplit("/", 1)[-1] else f"{config.model}:latest"
            return any(entry.get("name") == model or entry.get("model") == model
                       for entry in response.json()["models"])

        if config.name == "gemini":
            model = quote(config.model.removeprefix("models/"), safe="")
            response = await client.get(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}",
                headers={"x-goog-api-key": config.credential},
            )
            response.raise_for_status()
            return "generateContent" in response.json().get("supportedGenerationMethods", [])

        headers = {"Authorization": f"Bearer {config.credential}"}
        if config.name == "groq":
            response = await client.get("https://api.groq.com/openai/v1/models", headers=headers)
            response.raise_for_status()
            return any(model.get("id") == config.model for model in response.json()["data"])

        response = await client.get(
            f"https://huggingface.co/api/models/{quote(config.model, safe='/')}",
            headers=headers, params={"expand": "inferenceProviderMapping"},
        )
        response.raise_for_status()
        mapping = response.json().get("inferenceProviderMapping") or {}
        entry = mapping.get(config.inference_provider) or {}
        return entry.get("status") == "live" and entry.get("task") == "conversational"


_metadata_cache: dict[str, tuple[float, str]] = {}
_metadata_lock = asyncio.Lock()


async def provider_status() -> tuple[str, bool, str]:
    """Report the default provider independently from core service readiness."""
    name = get_settings().llm_provider
    try:
        config = get_provider_config(name)
    except ProviderUnavailable:
        return name, False, "unconfigured"

    if name != "ollama" and not get_settings().llm_metadata_probes:
        return name, True, "not_checked"

    async with _metadata_lock:
        cached = _metadata_cache.get(name)
        if cached is not None and monotonic() < cached[0]:
            return name, True, cached[1]
        try:
            reachable = await asyncio.wait_for(_check_metadata(config), timeout=2.5)
            result = "metadata_available" if reachable else "unavailable"
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, TimeoutError):
            result = "unavailable"
        _metadata_cache[name] = (monotonic() + 60, result)
        return name, True, result
