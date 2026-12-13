"""Citation validation shared by account and anonymous messages."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class SourceCitation(BaseModel):
    """A citation embedded in its message."""

    model_config = ConfigDict(from_attributes=True)

    file: str
    page: int = Field(ge=1)
    chunk_id: Optional[str] = None
    score: Optional[float] = Field(default=None, allow_inf_nan=False, description="Raw Chroma distance for new citations. Lower is closer.")
    excerpt: Optional[str] = None
    source_id: Optional[str] = None
    document_id: Optional[str] = None
    rank: Optional[int] = Field(default=None, ge=1)

    @field_validator("file")
    @classmethod
    def filename_only(cls, value: str) -> str:
        name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if not name or name in {".", ".."}:
            raise ValueError("A PDF filename is required")
        return name


def read_embedded_citations(value) -> list[SourceCitation]:
    """Accept older embedded shapes without rewriting stored messages."""
    if isinstance(value, Mapping):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []

    parsed = []
    for item in value:
        if isinstance(item, Mapping):
            item = dict(item)
            if "file" not in item:
                item["file"] = (
                    item.get("original_filename") or item.get("original_source")
                    or item.get("filename") or item.get("source")
                )
        try:
            parsed.append(SourceCitation.model_validate(item))
        except ValidationError:
            continue
    return parsed
