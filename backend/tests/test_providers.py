"""Provider configuration checks with synthetic credentials and HTTP responses."""

import httpx
import pytest

from app.config import Settings
from app.services import llm_service, provider_config


@pytest.fixture
def settings(monkeypatch):
    config = Settings(
    _env_file=None,
    secret_key="s" * 48,
    llm_provider="gemini",
    gemini_model=None,
    gemini_api_key=None,
    llm_metadata_probes=False,
)
    monkeypatch.setattr(provider_config, "get_settings", lambda: config)
    monkeypatch.setattr(provider_config, "_metadata_cache", {})
    monkeypatch.setattr(llm_service, "_llm_cache", {})
    return config

def test_groq_adapter_uses_correct_api_base_url(settings):
    settings.groq_api_key = "test-credential"
    settings.groq_model = "test-groq-model"

    adapter = llm_service.get_llm("groq")

    assert str(
        adapter.async_client._client.base_url
    ).rstrip("/") == "https://api.groq.com"

def test_selected_provider_does_not_fall_back(settings):
    settings.llm_provider = "ollama"
    settings.ollama_model = "test-local-model"
    assert provider_config.get_provider_config().name == "ollama"
    with pytest.raises(provider_config.ProviderUnavailable, match="GEMINI_MODEL"):
        provider_config.get_provider_config("gemini")
    settings.gemini_model = "test-gemini-model"
    with pytest.raises(provider_config.ProviderUnavailable, match="GEMINI_API_KEY"):
        provider_config.get_provider_config("gemini")
    with pytest.raises(provider_config.ProviderUnavailable, match="unsupported"):
        provider_config.get_provider_config("unknown")


@pytest.mark.parametrize(
    "name, expected",
    [
        ("gemini", "ChatGoogleGenerativeAI"),
        ("groq", "ChatGroq"),
        ("ollama", "Ollama"),
        ("huggingface", "ChatHuggingFace"),
    ],
)
def test_adapter_constructs_without_generation(settings, name, expected):
    settings.gemini_api_key = "test-credential"
    settings.gemini_model = "test-gemini-model"
    settings.groq_api_key = "test-credential"
    settings.groq_model = "test-groq-model"
    settings.ollama_model = "test-ollama-model"
    settings.huggingface_api_token = "hf_test_credential"
    settings.huggingface_model = "test-owner/test-huggingface-model"
    settings.huggingface_inference_provider = "together"
    assert type(llm_service.get_llm(name)).__name__ == expected


async def test_cloud_status_is_opt_in_and_cached(settings, monkeypatch):
    settings.gemini_model = "test-gemini-model"
    settings.gemini_api_key = "test-credential"
    probes = []

    async def check(config):
        probes.append(config.name)
        return False

    monkeypatch.setattr(provider_config, "_check_metadata", check)
    assert await provider_config.provider_status() == ("gemini", True, "not_checked")
    assert probes == []
    settings.llm_metadata_probes = True
    assert await provider_config.provider_status() == ("gemini", True, "unavailable")
    assert await provider_config.provider_status() == ("gemini", True, "unavailable")
    assert probes == ["gemini"]


async def test_ollama_inventory_checks_the_exact_configured_model(settings, monkeypatch):
    settings.llm_provider = "ollama"
    settings.ollama_model = "test-ollama-model"
    urls = []
    async_client = httpx.AsyncClient

    def inventory(request):
        urls.append(str(request.url))
        return httpx.Response(200, json={"models": [{"name": "test-ollama-model:latest"}]})

    monkeypatch.setattr(provider_config.httpx, "AsyncClient", lambda **kwargs: async_client(
        transport=httpx.MockTransport(inventory), **kwargs
    ))
    assert await provider_config.provider_status() == ("ollama", True, "metadata_available")
    assert urls == ["http://localhost:11434/api/tags"]


@pytest.mark.parametrize("name", ["gemini", "groq", "huggingface"])
async def test_cloud_adapter_forwards_distinct_sdk_chunks(settings, monkeypatch, name):
    from langchain_core.prompts import ChatPromptTemplate

    settings.gemini_api_key = "test-credential"
    settings.gemini_model = "test-gemini-model"
    settings.groq_api_key = "test-credential"
    settings.groq_model = "test-groq-model"
    settings.huggingface_api_token = "hf_test_credential"
    settings.huggingface_model = "test-owner/test-huggingface-model"
    settings.huggingface_inference_provider = "together"
    adapter = llm_service.get_llm(name)
    calls = []

    async def mock_sdk_stream(*args, **kwargs):
        calls.append(kwargs)

        async def chunks():
            for text in ("one ", "two [S1]"):
                if name == "gemini":
                    from google.genai.types import Candidate, Content, GenerateContentResponse, Part

                    yield GenerateContentResponse(candidates=[
                        Candidate(content=Content(role="model", parts=[Part(text=text)])),
                    ])
                else:
                    yield {"id": "mock-id", "choices": [{"delta": {"role": "assistant", "content": text}}]}

        return chunks()

    if name == "gemini":
        monkeypatch.setattr(type(adapter.client.aio.models), "generate_content_stream", mock_sdk_stream)
    elif name == "groq":
        monkeypatch.setattr(adapter.async_client, "create", mock_sdk_stream)
    else:
        monkeypatch.setattr(adapter.llm.async_client, "chat_completion", mock_sdk_stream)

    prompt = ChatPromptTemplate.from_messages([("human", "Only synthetic evidence")]).format_prompt()
    prepared = llm_service.PreparedAnswer([], adapter, prompt)
    assert llm_service.streaming_mode(prepared) == "native"
    assert [text async for text in llm_service.stream_answer_text(prepared, native=True)] == ["one ", "two [S1]"]
    assert len(calls) == 1
    if name != "gemini":
        assert calls[0]["stream"] is True


async def test_ollama_adapter_receives_the_first_http_delta_before_the_second(settings):
    import asyncio
    import json
    from contextlib import aclosing

    from langchain_core.prompts import ChatPromptTemplate

    release = asyncio.Event()
    requests = []
    parts = [b'{"response":"first ","done":false}\n', b'{"response":"second [S1]","done":true}\n']

    async def respond(reader, writer):
        try:
            raw_headers = await reader.readuntil(b"\r\n\r\n")
            headers = dict(line.lower().split(b":", 1) for line in raw_headers.split(b"\r\n")[1:] if b":" in line)
            request = json.loads(await reader.readexactly(int(headers[b"content-length"])))
            requests.append((raw_headers.split(b"\r\n", 1)[0], request))
            header = f"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nContent-Length: {sum(map(len, parts))}\r\nConnection: close\r\n\r\n".encode()
            writer.write(header + parts[0])
            await writer.drain()
            await release.wait()
            writer.write(parts[1])
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    try:
        port = server.sockets[0].getsockname()[1]
        settings.ollama_model = "synthetic-local"
        settings.ollama_base_url = f"http://127.0.0.1:{port}"
        adapter = llm_service.get_llm("ollama")
        prompt = ChatPromptTemplate.from_messages([("human", "Only synthetic evidence")]).format_prompt()
        prepared = llm_service.PreparedAnswer([], adapter, prompt)
        assert llm_service.streaming_mode(prepared) == "native"
        async with aclosing(llm_service.stream_answer_text(prepared, native=True)) as stream:
            assert await asyncio.wait_for(anext(stream), 3) == "first "
            release.set()
            assert [text async for text in stream] == ["second [S1]"]
        assert requests[0][0] == b"POST /api/generate HTTP/1.1"
        assert requests[0][1]["model"] == "synthetic-local"
    finally:
        release.set()
        server.close()
        await server.wait_closed()
