"""Retired transport boundaries."""

from fastapi.testclient import TestClient
import pytest
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from app import main


@pytest.mark.parametrize("prefix", ["/api/v1", "/api/integration"])
def test_retired_routes_are_unregistered_and_reject_http_and_upgrade(monkeypatch, prefix):
    monkeypatch.setattr(main._settings, "api_v1_prefix", prefix)
    app = main.create_application()

    def registered(routes):
        for route in routes:
            yield route
            included = getattr(route, "original_router", None)
            if included is not None:
                yield from registered(included.routes)
            yield from registered(getattr(route, "routes", ()))

    assert not any(isinstance(route, WebSocketRoute) for route in registered(app.routes))
    paths = app.openapi()["paths"]
    assert prefix + "/session" in paths
    assert not any(path.endswith(("/ws/ticket", "/ws/query")) for path in paths)
    http = TestClient(app)
    assert http.post(prefix + "/query/ws/ticket", json={"chat_id": "unused"}).status_code == 404
    assert http.get(prefix + "/query/ws/query").status_code == 404
    with pytest.raises(WebSocketDisconnect):
        with http.websocket_connect(prefix + "/query/ws/query"):
            pytest.fail("The retired route accepted an upgrade")
