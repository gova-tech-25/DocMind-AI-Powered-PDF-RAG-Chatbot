"""Account paths stay retired under both default and configured API prefixes."""

import pytest
from fastapi.testclient import TestClient

from app import main


OPERATIONS = [
    ("POST", "/auth/register"), ("POST", "/auth/login"), ("POST", "/auth/refresh"),
    ("POST", "/auth/logout"), ("GET", "/auth/me"),
    ("GET", "/chats/"), ("POST", "/chats/"),
    ("GET", "/chats/sample"), ("PATCH", "/chats/sample"), ("DELETE", "/chats/sample"),
    ("GET", "/chats/sample/messages"), ("POST", "/chats/sample/clear"),
    ("GET", "/messages/"), ("GET", "/messages/sample"), ("DELETE", "/messages/sample"),
    ("GET", "/documents/"), ("GET", "/documents/sample"), ("DELETE", "/documents/sample"),
    ("POST", "/documents/upload"), ("POST", "/documents/upload-multi"),
    ("POST", "/documents/sample/reprocess"),
    ("POST", "/query/"), ("POST", "/query/q"), ("POST", "/query/stream"),
]


@pytest.mark.parametrize("prefix", ["/api/v1", "/integration"])
def test_account_operations_are_unregistered(prefix, monkeypatch):
    monkeypatch.setattr(main._settings, "api_v1_prefix", prefix)
    app = main.create_application()
    paths = app.openapi()["paths"]
    assert prefix + "/session" in paths
    assert prefix + "/health/ready" in paths
    assert all(path.split("/")[-1] != "login" for path in paths)
    http = TestClient(app)
    for method, path in OPERATIONS:
        response = http.request(method, prefix + path)
        assert response.status_code == 404, (method, path)
