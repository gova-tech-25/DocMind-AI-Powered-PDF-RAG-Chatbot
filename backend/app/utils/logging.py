"""Logging configuration using Loguru."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Optional

from loguru import logger

from app.config import get_settings

_settings = get_settings()
_WS_QUERY_STRING = re.compile(r'(/ws/(?:query|ticket))\?[^\s"\'<>]*')
_CREDENTIAL_HEADER = re.compile(r"sec-websocket-protocol|authorization|(?:set-)?cookie|x-docmind-csrf", re.IGNORECASE)
_TICKET_PROTOCOL = re.compile(r"docmind\.ticket\.[A-Za-z0-9_-]+")


def _redact_asgi_scope(value):
    if not isinstance(value, Mapping):
        return value
    path = value.get("path")
    if value.get("type") in {"http", "websocket"} or (
        isinstance(path, str) and path.endswith(("/ws/query", "/ws/ticket"))
    ):
        return {**value, "query_string": b"", "headers": "<omitted>", "subprotocols": "<omitted>"}
    if value.get("type") in {"http.request", "http.response.start", "http.response.body"}:
        return {key: "<omitted>" if key in {"headers", "body"} else item for key, item in value.items()}
    return value


class _CredentialLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, target, version, status = record.args
            if isinstance(target, str):
                # Keep the structured access record required by Uvicorn's access formatter.
                record.args = (client, method, target.partition("?")[0], version, status)
                return True

        if record.name == "uvicorn.asgi":
            # LogRecord unwraps a sole mapping argument. Uvicorn also logs scopes in tuples.
            if isinstance(record.args, Mapping):
                record.args = _redact_asgi_scope(record.args)
            elif isinstance(record.args, tuple):
                record.args = tuple(_redact_asgi_scope(arg) for arg in record.args)
        try:
            message = record.getMessage()
        except Exception:
            # A malformed record may contain credentials in either its template or arguments.
            message = "Log message omitted because formatting failed"
            record.msg, record.args = message, ()
        if _CREDENTIAL_HEADER.search(message):
            safe = "WebSocket credential header detail omitted"
        else:
            safe = _TICKET_PROTOCOL.sub("docmind.ticket.<omitted>", _WS_QUERY_STRING.sub(r"\1", message))
        if safe != message:
            record.msg, record.args = safe, ()
        if record.exc_info:
            try:
                exception_text = str(record.exc_info[1])
            except Exception:
                record.exc_info = record.exc_text = None
            else:
                if any(pattern.search(exception_text) for pattern in
                       (_CREDENTIAL_HEADER, _TICKET_PROTOCOL, _WS_QUERY_STRING)):
                    record.exc_info = record.exc_text = None
        return True


_credential_filter = _CredentialLogFilter()


def setup_logging(log_file: Optional[str] = None) -> None:
    """Configure Loguru logger."""
    logger.remove()
    for name in ("uvicorn.access", "uvicorn.error", "uvicorn.asgi", "websockets.server"):
        logging.getLogger(name).addFilter(_credential_filter)

    log_format = (
        "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
        "<level>{message}</level>"
    )

    logger.add(
        sys.stdout,
        format=log_format,
        level=_settings.log_level,
        colorize=True,
        diagnose=False,
    )

    if log_file:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        logger.add(
            log_path,
            format=log_format,
            level=_settings.log_level,
            rotation="10 MB",
            retention="7 days",
            compression="zip",
            diagnose=False,
        )


def get_logger(name: str):
    """Get a logger instance for a module."""
    return logger.bind(module=name)


setup_logging()
