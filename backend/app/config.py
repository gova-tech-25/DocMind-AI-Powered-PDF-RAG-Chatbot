"""Application configuration using Pydantic Settings."""

from __future__ import annotations

from functools import lru_cache
from typing import List, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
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

    # LLM Providers
    llm_provider: str = "gemini"
    gemini_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    groq_model: str = "llama3-8b-8192"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1"
    huggingface_api_token: Optional[str] = None
    huggingface_model: str = "mistralai/Mistral-7B-Instruct-v0.2"

    # Embeddings
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    # Retrieval
    retrieval_k: int = 4

    # File Upload
    upload_dir: str = "./uploads"
    max_file_size_mb: int = 50
    allowed_extensions: List[str] = [".pdf"]

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # CORS
    cors_origins: List[str] = [
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
    ]

    # Logging
    log_level: str = "INFO"

    @property
    def upload_path(self) -> str:
        return self.upload_dir

    @property
    def chroma_path(self) -> str:
        return self.chroma_persist_dir


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()