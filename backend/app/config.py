"""Application configuration using Pydantic Settings."""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path
from typing import Annotated, List, Optional
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
import json


def default_session_database() -> str:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return str(base / "DocMind" / "temporary" / "sessions.sqlite3")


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
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    # ChromaDB
    chroma_persist_dir: str = "./vectorstore"
    chroma_collection_prefix: str = "user_"

    # Anonymous session CSRF signing
    secret_key: str = Field(..., min_length=32)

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

    # Private anonymous-session storage and limits.
    anonymous_session_db_path: str = Field(default_factory=default_session_database)
    anonymous_session_inactivity_seconds: int = Field(3600, ge=1, le=31_536_000)
    anonymous_session_busy_timeout_ms: int = Field(250, ge=1, le=5000)
    anonymous_session_allowed_origins: Annotated[List[str], NoDecode] = Field(default_factory=list)
    anonymous_session_allow_insecure_local: bool = False
    anonymous_session_max_requests: int = Field(8, ge=1, le=128)
    anonymous_session_creations_per_minute: int = Field(30, ge=1, le=10000)
    anonymous_session_activities_per_minute: int = Field(120, ge=1, le=10000)
    anonymous_session_max_records: int = Field(10000, ge=1, le=1000000)
    anonymous_session_sweep_seconds: float = Field(60, ge=0.05, le=3600, allow_inf_nan=False)
    anonymous_session_cleanup_batch: int = Field(25, ge=1, le=1000)
    anonymous_session_drain_seconds: float = Field(2, gt=0, le=30, allow_inf_nan=False)
    anonymous_session_handler_seconds: float = Field(5, gt=0, le=30, allow_inf_nan=False)
    anonymous_session_retry_seconds: float = Field(5, gt=0, le=3600, allow_inf_nan=False)
    anonymous_session_retry_max_seconds: float = Field(3600, ge=3600, le=86400, allow_inf_nan=False)
    anonymous_session_operation_limit: int = Field(128, ge=8, le=1024)
    anonymous_session_operation_poll_seconds: float = Field(1, ge=0.05, le=60, allow_inf_nan=False)
    anonymous_session_completed_retention_seconds: int = Field(86400, ge=3600, le=604800)
    anonymous_pdf_enabled: bool = False
    anonymous_index_enabled: bool = False
    anonymous_conversations_enabled: bool = False
    anonymous_query_enabled: bool = False
    anonymous_generation_enabled: bool = False
    anonymous_query_concurrency: int = Field(4, ge=1, le=8)
    anonymous_generation_timeout_seconds: float = Field(45, ge=0.05, le=90)
    anonymous_conversations_per_session: int = Field(100, ge=1, le=1000)
    anonymous_pdf_root: str | None = None

    # CORS
    cors_origins: Annotated[List[str], NoDecode] = [
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
    ]

    # Logging
    log_level: str = "INFO"

    def validate_anonymous_features(self) -> None:
        """Fail closed on inconsistent feature selections before registering routes."""
        if self.anonymous_conversations_enabled and not self.anonymous_pdf_enabled:
            raise RuntimeError("Anonymous conversations require private anonymous PDF storage")
        if self.anonymous_index_enabled and not self.anonymous_pdf_enabled:
            raise RuntimeError("Anonymous indexing requires private anonymous PDF storage")
        if self.anonymous_query_enabled and not (
            self.anonymous_conversations_enabled and self.anonymous_index_enabled
        ):
            raise RuntimeError("Anonymous queries require conversations and private indexing")
        if self.anonymous_generation_enabled and not self.anonymous_query_enabled:
            raise RuntimeError("Anonymous generation requires anonymous queries")

    @field_validator("anonymous_session_db_path")
    @classmethod
    def _session_database_outside_source(cls, value: str) -> str:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("Use an absolute anonymous-session database path outside source and synchronized storage")
        path = path.resolve()
        source = Path(__file__).resolve().parent
        forbidden = [source, source.parent / "tests"]
        if (source.parent.parent / ".git").exists():
            forbidden.append(source.parent.parent)
        if any(path.is_relative_to(root) for root in forbidden) or any("onedrive" in p.lower() for p in path.parts):
            raise ValueError("Keep anonymous-session storage outside source and synchronized storage")
        return str(path)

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

    @field_validator("cors_origins", "allowed_extensions", "anonymous_session_allowed_origins", mode="before")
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

    @field_validator("anonymous_session_allowed_origins")
    @classmethod
    def _validate_anonymous_origins(cls, values: list[str]) -> list[str]:
        for value in values:
            origin = urlsplit(value)
            if (
                origin.scheme not in {"http", "https"}
                or not origin.hostname or origin.username is not None
                or origin.path or "*" in value or any(c.isspace() or c in "?#" for c in value)
                or value != f"{origin.scheme}://{origin.netloc}"
            ):
                raise ValueError("Set ANONYMOUS_SESSION_ALLOWED_ORIGINS to exact HTTP(S) origins")
            _ = origin.port
        return values


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
