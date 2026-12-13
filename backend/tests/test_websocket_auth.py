"""Defensive log-redaction checks for HTTP and rejected legacy transport input."""

import logging

import pytest
from uvicorn.logging import AccessFormatter

from app.utils.logging import _CredentialLogFilter

ISSUE = "/api/v1/query/ws/ticket"
CONNECT = "/api/v1/query/ws/query"
CANARY = "synthetic-credential-marker"
LEGACY_TICKET_PREFIX = "docmind.ticket."
LEGACY_QUERY_PROTOCOL = "docmind.query.v1"


def test_websocket_credentials_redacted_from_uvicorn_records(caplog):
    with caplog.at_level(logging.DEBUG):
        path = f"{CONNECT}?token={CANARY}"
        logging.getLogger("uvicorn.error").info('WebSocket %s [denied]', path)
        logging.getLogger("uvicorn.access").info('%s %s %s %s %s', "local", "GET", path, "1.1", 403)
        logging.getLogger("uvicorn.error").debug("Sec-WebSocket-Protocol: %s", LEGACY_TICKET_PREFIX + CANARY)
        logging.getLogger("uvicorn.asgi").debug("ASGI Started %s", {
            "type": "websocket", "path": CONNECT, "query_string": CANARY.encode(),
            "subprotocols": [LEGACY_QUERY_PROTOCOL, LEGACY_TICKET_PREFIX + CANARY],
        })
        try:
            raise ValueError("Sec-WebSocket-Protocol: " + LEGACY_TICKET_PREFIX + CANARY)
        except ValueError:
            logging.getLogger("uvicorn.error").exception("Invalid handshake header")
    messages = " ".join(record.getMessage() for record in caplog.records)
    assert CANARY not in messages and CONNECT in messages and "[denied]" in messages
    assert CANARY not in caplog.text


@pytest.mark.parametrize(("scope_type", "path"), [("websocket", CONNECT), ("http", ISSUE)])
@pytest.mark.parametrize(("template", "prefix"), [
    ("ASGI scope=%s", ()),
    ("ASGI %(type)s %(path)s query=%(query_string)r protocols=%(subprotocols)s", ()),
    ("%s [%d] Started scope=%s", ("ASGI", 42)),
], ids=["mapping-positional", "mapping-named", "tuple"])
def test_asgi_scope_redaction_preserves_formatting(scope_type, path, template, prefix):
    scope = {
        "type": scope_type,
        "path": path,
        "query_string": f"token={CANARY}".encode(),
        "headers": [(b"authorization", CANARY.encode())],
        "subprotocols": [LEGACY_QUERY_PROTOCOL, LEGACY_TICKET_PREFIX + CANARY],
    }
    record = logging.LogRecord("uvicorn.asgi", logging.DEBUG, "", 0, template, (*prefix, scope), None)
    original_args_type = type(record.args)
    credential_filter = _CredentialLogFilter()
    formatter = logging.Formatter("%(name)s %(message)s")

    assert credential_filter.filter(record)
    formatted = formatter.format(record)
    assert type(record.args) is original_args_type
    assert path in formatted and scope_type in formatted and "<omitted>" in formatted
    assert CANARY not in formatted
    if prefix:
        assert "ASGI [42]" in formatted
    assert scope["query_string"] == f"token={CANARY}".encode()

    assert credential_filter.filter(record)
    assert formatter.format(record) == formatted


@pytest.mark.parametrize(("logger_name", "template", "args", "expected"), [
    ("uvicorn.asgi", "ASGI ready", (), "ASGI ready"),
    ("uvicorn.asgi", "ASGI %(path)s", ({"type": "http", "path": "/health"},), "ASGI /health"),
    ("uvicorn.asgi", "ASGI path=%(path)r", ({"type": "http", "path": None},), "ASGI path=None"),
    ("uvicorn.asgi", "ASGI scope=%s", ({},), "ASGI scope={}"),
    ("uvicorn.asgi", "ASGI count=%d", (12,), "ASGI count=12"),
    ("uvicorn.asgi", "ASGI %s %s", (CANARY,), "Log message omitted because formatting failed"),
    ("uvicorn.access", "%s %s %s %s %s", ("local", "GET", 12, "1.1", 200), "local GET 12 1.1 200"),
])
def test_credential_filter_handles_ordinary_and_unexpected_records(logger_name, template, args, expected):
    record = logging.LogRecord(logger_name, logging.DEBUG, "", 0, template, args, None)

    assert _CredentialLogFilter().filter(record)
    assert record.getMessage() == expected


def test_credential_filter_preserves_uvicorn_access_formatting():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("local", "GET", f"{CONNECT}?token={CANARY}", "1.1", 403), None)
    credential_filter = _CredentialLogFilter()
    formatter = AccessFormatter("%(client_addr)s %(request_line)s %(status_code)s", use_colors=False)

    assert credential_filter.filter(record)
    formatted = formatter.format(record)
    assert formatted == f"local GET {CONNECT} HTTP/1.1 403 Forbidden"
    assert credential_filter.filter(record)
    assert formatter.format(record) == formatted
