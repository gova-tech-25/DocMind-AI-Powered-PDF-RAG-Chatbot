"""Validate names used by account and anonymous document storage."""

from unicodedata import category

from app.core.exceptions import DocumentFailure


def safe_filename(name: str | None) -> str:
    if (not name or not name.strip() or len(name) > 255 or name in {".", ".."}
            or any(char in '<>:"/\\|?*' or category(char) in {"Cc", "Cf"} for char in name)):
        raise DocumentFailure("invalid_filename")
    return name
