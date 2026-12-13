"""Metadata passed to shared retrieval and query rewriting."""

from typing import Protocol

from pydantic import BaseModel, Field, field_validator


class ConversationTurn(Protocol):
    @property
    def role(self) -> str: ...

    @property
    def content(self) -> str: ...


class RetrievalDocument(BaseModel):
    id: str = Field(alias="_id", pattern=r"^[0-9a-fA-F]{24}$")
    filename: str
    original_filename: str

    @field_validator("id")
    @classmethod
    def normalize_id(cls, value: str) -> str:
        return value.lower()
