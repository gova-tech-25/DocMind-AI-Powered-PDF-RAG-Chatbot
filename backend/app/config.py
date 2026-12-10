"""Application configuration using Pydantic Settings."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, List, Optional
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
import json


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    # App
    app_name: str = "PDF RAG Chatbot API"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    # MongoDB
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_db: str = "pdf_chatbot"

    # ChromaDB
    chroma_persist_dir: str = "./vectorstore"
    chroma_collection_prefix: str = "user_"

    # Auth
    secret_key: str = Field(..., min_length=32)
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 30

    # WebSocket query authentication
    ws_allowed_origins: Annotated[List[str], NoDecode] = Field(default_factory=list)
    ws_allow_insecure_local: bool = False
    ws_ticket_ttl_seconds: int = Field(30, ge=1, le=60)

    # LLM Providers
    llm_provider: str = "gemini"
    gemini_api_key: Optional[str] = None
    gemini_model: Optional[str] = None
    groq_api_key: Optional[str] = None
    groq_model: Optional[str] = None
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: Optional[str] = None
    huggingface_api_token: Optional[str] = None
    huggingface_model: Optional[str] = None
    huggingface_inference_provider: Optional[str] = None
    llm_metadata_probes: bool = False

    # Embeddings
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    # Retrieval
    retrieval_k: int = 4

    # File Upload
    upload_dir: str = "./uploads"
    max_file_size_mb: int = 50
    allowed_extensions: Annotated[List[str], NoDecode] = [".pdf"]
    single_upload_body_bytes: int = Field(52 * 1024 * 1024, ge=1)
    batch_upload_body_bytes: int = Field(105 * 1024 * 1024, ge=1)
    upload_max_files: int = Field(5, ge=1)
    upload_max_fields: int = Field(5, ge=0)
    upload_max_field_bytes: int = Field(16 * 1024, ge=1)
    upload_max_concurrent: int = Field(2, ge=1)
    upload_body_timeout_seconds: float = Field(120, gt=0, allow_inf_nan=False)
    json_body_bytes: int = Field(1024 * 1024, ge=1)

    # Redis
    redis_url: Optional[str] = None

    # CORS
    cors_origins: Annotated[List[str], NoDecode] = [
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
    ]

    # Logging
    log_level: str = "INFO"

    @field_validator("llm_provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        provider = value.strip().lower()
        if provider not in {"gemini", "groq", "ollama", "huggingface"}:
            raise ValueError("Select gemini, groq, ollama, or huggingface for LLM_PROVIDER")
        return provider

    @field_validator("secret_key")
    @classmethod
    def _reject_example_secret(cls, value: str) -> str:
        candidate = value.strip().lower()
        if len(candidate) < 32 or candidate in {
            "please-change-this-super-secret-key-32",
            "your-super-secret-key-min-32-chars",
            "your-very-secure-production-secret-key-here",
        }:
            raise ValueError("Set SECRET_KEY to a unique signing key of at least 32 characters")
        return value

    @field_validator("cors_origins", "allowed_extensions", "ws_allowed_origins", mode="before")
    @classmethod
    def _split_comma(cls, v):
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
                if isinstance(parsed, list):
                    return parsed
            except Exception:
                pass
            return [s.strip() for s in v.split(",") if s.strip()]
        return v

    @field_validator("ws_allowed_origins")
    @classmethod
    def _validate_ws_origins(cls, values: list[str]) -> list[str]:
        for value in values:
            origin = urlsplit(value)
            if (
                origin.scheme not in {"http", "https"}
                or not origin.hostname or origin.username is not None
                or origin.path or "*" in value or any(c.isspace() or c in "?#" for c in value)
                or value != f"{origin.scheme}://{origin.netloc}"
            ):
                raise ValueError("Set WS_ALLOWED_ORIGINS to exact HTTP(S) origins")
            _ = origin.port
        return values


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
