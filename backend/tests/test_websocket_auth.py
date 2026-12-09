"""Defensive WebSocket authorization checks using disposable accounts and MongoDB."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import logging
from threading import Barrier, Event
import asyncio
from uuid import uuid4

from anyio import CancelScope, fail_after
from anyio.lowlevel import checkpoint
from bson import ObjectId
from pydantic import ValidationError
from pymongo.errors import ConnectionFailure
import pytest
from starlette.websockets import WebSocketDisconnect
from uvicorn.logging import AccessFormatter

from app.config import Settings, get_settings
from app import database
from app.api.v1.query import query as query_api
from app.services import llm_service, websocket_tickets as tickets
from app.services.auth_service import create_access_token, decode_token
from app.utils.logging import _CredentialLogFilter
from test_rag_pipeline import (
    API, LOCAL_ORIGIN, LOCAL_WEBSOCKET, QUESTION, RecordingProvider,
    account, isolated_rag, messages, new_chat, upload,
)

ISSUE = API + "/query/ws/ticket"
CONNECT = API + "/query/ws/query"
CANARY = "synthetic-private-credential-canary"


def _issue(http, headers, chat_id):
    response = http.post(ISSUE, headers=headers, json={"chat_id": chat_id})
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"ticket", "expires_at"}
    return response.json()["ticket"]


def _connect(http, chat_id, ticket=None, *, origin=LOCAL_ORIGIN, path=None, forwarded=None):
    protocols = [tickets.QUERY_PROTOCOL]
    if ticket:
        protocols.append(tickets.TICKET_PREFIX + ticket)
    return http.websocket_connect(
        LOCAL_WEBSOCKET + (path if path is not None else CONNECT + f"?chat_id={chat_id}"),
        headers={**({"Origin": origin} if origin is not None else {}), **(forwarded or {})},
        subprotocols=protocols,
    )


def _denied(connection):
    with pytest.raises(WebSocketDisconnect) as error:
        with connection:
            pytest.fail("Unauthorized handshake was accepted")
    assert error.value.code == 1008
    assert error.value.reason == "WebSocket authorization failed"


def _register(http):
    credentials = {"email": f"ws-{uuid4().hex}@example.com", "password": "Synthetic-Session-Password!"}
    response = http.post(API + "/auth/register", json=credentials)
    assert response.status_code == 201
    return credentials, response.json()


def _bearer(token):
    return {"Authorization": "Bearer " + token}


def test_websocket_ticket_issue_requires_access_and_chat_ownership(isolated_rag):
    http, mongo = isolated_rag
    owner, access = account(http)
    other, _ = account(http)
    chat = new_chat(http, owner)
    assert http.post(ISSUE, json={"chat_id": chat}).status_code == 401
    assert http.post(ISSUE, headers=other, json={"chat_id": chat}).status_code == 404
    assert http.post(ISSUE, headers=owner, json={"chat_id": "missing"}).status_code == 404
    claims = decode_token(access)
    legacy = create_access_token(claims["sub"])
    assert http.get(API + "/auth/me", headers=_bearer(legacy)).status_code == 200
    assert http.post(ISSUE, headers=_bearer(legacy), json={"chat_id": chat}).status_code == 401

    ticket = _issue(http, owner, chat)
    digest = sha256(ticket.encode("ascii")).hexdigest()
    stored = mongo.websocket_tickets.find_one({"_id": digest})
    assert stored["session_id"] == claims["sid"]
    assert stored["user_id"] == claims["sub"]
    assert stored["chat_id"] == chat and stored["purpose"] == tickets.PURPOSE
    assert ticket not in str(stored)

    with _connect(http, chat, ticket) as ws:
        assert ws.accepted_subprotocol == tickets.QUERY_PROTOCOL
    assert mongo.websocket_tickets.find_one({"_id": digest}) is None
    _denied(_connect(http, chat, ticket))
    with _connect(http, chat, _issue(http, owner, chat)) as ws:
        assert ws.accepted_subprotocol == tickets.QUERY_PROTOCOL


@pytest.mark.parametrize("variant", ["missing-ticket", "invalid-ticket", "no-origin", "wrong-origin", "legacy", "duplicate-chat"])
def test_websocket_denies_invalid_handshakes_without_burning_ticket(isolated_rag, variant):
    http, _ = isolated_rag
    headers, token = account(http)
    chat = new_chat(http, headers)
    ticket = _issue(http, headers, chat)
    connection = {
        "missing-ticket": lambda: _connect(http, chat),
        "invalid-ticket": lambda: _connect(http, chat, "x" * 43),
        "no-origin": lambda: _connect(http, chat, ticket, origin=None),
        "wrong-origin": lambda: _connect(http, chat, ticket, origin="https://example.invalid"),
        "legacy": lambda: _connect(http, chat, ticket, path=f"{CONNECT}?chat_id={chat}&token={token}"),
        "duplicate-chat": lambda: _connect(http, chat, ticket, path=f"{CONNECT}?chat_id={chat}&chat_id={chat}"),
    }[variant]
    _denied(connection())
    with _connect(http, chat, ticket):
        pass


def test_websocket_expiry_and_purpose_are_part_of_atomic_consume(isolated_rag, monkeypatch):
    http, mongo = isolated_rag
    # Hold the stale record in an isolated collection without a TTL index.
    collection = "ws_expiry_without_ttl"
    monkeypatch.setattr(tickets, "get_websocket_tickets", lambda: database.get_mongo_client()[mongo.name][collection])
    headers, _ = account(http)
    chat = new_chat(http, headers)
    for value in (
        {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
        {"purpose": "synthetic-other-purpose"},
    ):
        ticket = _issue(http, headers, chat)
        digest = sha256(ticket.encode("ascii")).hexdigest()
        assert mongo[collection].update_one({"_id": digest}, {"$set": value}).matched_count == 1
        _denied(_connect(http, chat, ticket))
        assert mongo[collection].find_one({"_id": digest}) is not None


def test_websocket_ticket_and_turn_are_bound_to_one_chat(isolated_rag):
    http, _ = isolated_rag
    owner, _ = account(http)
    other, _ = account(http)
    owned = new_chat(http, owner)
    sibling = new_chat(http, owner)
    foreign = new_chat(http, other)
    ticket = _issue(http, owner, owned)
    for wrong in (sibling, foreign):
        _denied(_connect(http, wrong, ticket))
    with _connect(http, owned, ticket) as ws:
        for wrong in (sibling, foreign):
            ws.send_json({"question": "Synthetic question", "chat_id": wrong})
            assert ws.receive_json() == {"type": "error", "content": "Invalid query."}
    assert not messages(http, owner, sibling) and not messages(http, other, foreign)


def test_websocket_concurrent_consumption_has_one_winner(isolated_rag):
    http, _ = isolated_rag
    headers, _ = account(http)
    chat = new_chat(http, headers)
    ticket = _issue(http, headers, chat)
    gate = Barrier(2)

    def present_ticket():
        gate.wait(timeout=5)
        try:
            with _connect(http, chat, ticket):
                return True
        except WebSocketDisconnect as exc:
            assert exc.code == 1008
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: present_ticket(), range(2))) == [False, True]


def test_websocket_issuance_limit_is_shared_across_chats(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    monkeypatch.setattr(tickets, "WINDOW_SECONDS", 3600 * 24)
    first, _ = account(http)
    other, _ = account(http)
    chats = [new_chat(http, first) for _ in range(2)]
    for n in range(tickets.ISSUANCE_LIMIT):
        _issue(http, first, chats[n % 2])
    limited = http.post(ISSUE, headers=first, json={"chat_id": chats[-1]})
    assert limited.status_code == 429 and limited.headers["retry-after"] == "60"
    _issue(http, other, new_chat(http, other))


def test_websocket_concurrent_issuance_honors_shared_account_limit(isolated_rag, monkeypatch):
    http, mongo = isolated_rag
    monkeypatch.setattr(tickets, "WINDOW_SECONDS", 3600 * 24)
    credentials, auth = _register(http)
    first = _bearer(auth["access_token"])
    second_login = http.post(API + "/auth/login", json=credentials)
    assert second_login.status_code == 200
    second = _bearer(second_login.json()["access_token"])
    chats = [new_chat(http, first) for _ in range(2)]
    attempts = tickets.ISSUANCE_LIMIT + 4
    start = Barrier(attempts)

    def issue(index):
        start.wait(timeout=15)
        return http.post(ISSUE, headers=(first, second)[index % 2],
                         json={"chat_id": chats[index % 2]}).status_code

    with ThreadPoolExecutor(max_workers=attempts) as pool:
        statuses = list(pool.map(issue, range(attempts)))
    assert statuses.count(201) == tickets.ISSUANCE_LIMIT
    assert statuses.count(429) == 4
    assert mongo.websocket_tickets.count_documents({"user_id": decode_token(auth["access_token"])["sub"]}) == tickets.ISSUANCE_LIMIT


def test_websocket_issuance_and_consumption_fail_closed_on_store_failure(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    headers, _ = account(http)
    chat = new_chat(http, headers)
    ticket = _issue(http, headers, chat)

    def unavailable():
        raise ConnectionFailure(CANARY)

    monkeypatch.setattr(tickets, "get_websocket_tickets", unavailable)
    issued = http.post(ISSUE, headers=headers, json={"chat_id": chat})
    assert issued.status_code == 503 and CANARY not in issued.text
    _denied(_connect(http, chat, ticket))


def test_websocket_session_store_error_closes_active_socket(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    monkeypatch.setattr(tickets, "SESSION_CHECK_INTERVAL", 0.05)
    headers, _ = account(http)
    chat = new_chat(http, headers)
    held = _issue(http, headers, chat)
    pending = _issue(http, headers, chat)

    def unavailable():
        raise ConnectionFailure(CANARY)

    with _connect(http, chat, held) as ws:
        monkeypatch.setattr(tickets, "get_refresh_sessions", unavailable)
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 1008 and CANARY not in error.value.reason
    assert http.post(ISSUE, headers=headers, json={"chat_id": chat}).status_code == 503
    _denied(_connect(http, chat, pending))


def test_websocket_logout_revokes_pending_ticket_and_cancels_active_generation(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    monkeypatch.setattr(tickets, "SESSION_CHECK_INTERVAL", 0.05)
    credentials, tokens = _register(http)
    auth = _bearer(tokens["access_token"])
    upload(http, auth)
    chat = new_chat(http, auth)
    active = _issue(http, auth, chat)
    pending = _issue(http, auth, chat)
    other_session = http.post(API + "/auth/login", json=credentials)
    assert other_session.status_code == 200
    other = _bearer(other_session.json()["access_token"])
    closed = Event()

    class Provider:
        async def astream(self, _):
            try:
                yield "Uncommitted preview"
                await asyncio.Event().wait()
            finally:
                closed.set()

    monkeypatch.setattr(llm_service, "get_llm", lambda _: Provider())
    with _connect(http, chat, active) as ws:
        ws.send_json({"question": "Synthetic revocation check"})
        assert ws.receive_json()["type"] == "start"
        assert ws.receive_json()["content"] == "Uncommitted preview"
        assert http.post(API + "/auth/logout", json={"refresh_token": tokens["refresh_token"]}).status_code == 200
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 1008
    assert closed.wait(2)
    assert not messages(http, other, chat)
    assert http.post(ISSUE, headers=auth, json={"chat_id": chat}).status_code == 401
    _denied(_connect(http, chat, pending))
    with _connect(http, chat, _issue(http, other, chat)):
        pass


def test_websocket_active_socket_stops_at_access_expiry(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    monkeypatch.setattr(tickets, "SESSION_CHECK_INTERVAL", 0.1)
    headers, access = account(http)
    upload(http, headers)
    chat = new_chat(http, headers)
    claims = decode_token(access)
    closed = Event()

    class Provider:
        async def astream(self, _):
            try:
                yield "Expiry preview"
                await asyncio.Event().wait()
            finally:
                closed.set()

    monkeypatch.setattr(llm_service, "get_llm", lambda _: Provider())
    short = _bearer(create_access_token(claims["sub"], timedelta(seconds=5), session_id=claims["sid"]))
    with _connect(http, chat, _issue(http, short, chat)) as ws:
        ws.send_json({"question": "Synthetic expiry check"})
        assert ws.receive_json()["type"] == "start"
        assert ws.receive_json()["content"] == "Expiry preview"
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 1008
    assert closed.wait(2)
    assert not messages(http, headers, chat)


def test_websocket_insecure_transport_requires_local_opt_in(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    headers, _ = account(http)
    chat = new_chat(http, headers)
    ticket = _issue(http, headers, chat)
    monkeypatch.setattr(get_settings(), "ws_allow_insecure_local", False)
    forwarded = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "localhost",
                 "Forwarded": "proto=https;host=localhost", "X-Forwarded-Origin": LOCAL_ORIGIN}
    assert http.post(ISSUE, headers={**headers, **forwarded}, json={"chat_id": chat}).status_code == 403
    _denied(_connect(http, chat, ticket, forwarded=forwarded))
    assert tickets.transport_allowed("wss", "docmind.example")
    assert not tickets.transport_allowed("http", "docmind.example")


def test_insecure_websocket_requires_loopback_address(monkeypatch):
    monkeypatch.setattr(get_settings(), "ws_allow_insecure_local", True)
    assert tickets.transport_allowed("ws", "localhost", "127.0.0.1")
    assert tickets.transport_allowed("http", "::1", "::1")
    assert not tickets.transport_allowed("ws", "localhost", "192.0.2.10")
    assert not tickets.transport_allowed("http", "localhost", None)


def _revoke_account(mongo, access, *, delete=False):
    claims = decode_token(access)
    match = {"_id": ObjectId(claims["sub"])}
    if delete:
        assert mongo.users.delete_one(match).deleted_count == 1
    else:
        assert mongo.users.update_one(match, {"$set": {"is_active": False}}).modified_count == 1
    assert mongo.refresh_sessions.find_one({
        "_id": claims["sid"], "expires_at": {"$gt": datetime.now(timezone.utc)},
    }) is not None


def _assert_websocket_revoked(ws):
    with pytest.raises(WebSocketDisconnect) as error:
        ws.receive_json()
    assert error.value.code == 1008
    assert error.value.reason == "WebSocket authorization failed"


@pytest.mark.parametrize("delete", [False, True], ids=["disabled", "deleted"])
def test_account_revocation_rejects_next_turn(isolated_rag, monkeypatch, delete):
    http, mongo = isolated_rag
    # Keep the poll from masking a missing authorization check at turn admission.
    monkeypatch.setattr(tickets, "SESSION_CHECK_INTERVAL", 300)
    headers, access = account(http)
    chat = new_chat(http, headers)
    with _connect(http, chat, _issue(http, headers, chat)) as ws:
        assert ws.accepted_subprotocol == tickets.QUERY_PROTOCOL
        _revoke_account(mongo, access, delete=delete)
        ws.send_json({"question": "Synthetic question", "request_id": str(uuid4())})
        _assert_websocket_revoked(ws)
    assert mongo.messages.count_documents({"chat_id": chat}) == 0


def test_account_disable_before_commit_discards_turn(isolated_rag, monkeypatch):
    http, mongo = isolated_rag
    monkeypatch.setattr(tickets, "SESSION_CHECK_INTERVAL", 300)
    headers, access = account(http)
    chat = new_chat(http, headers)
    upload(http, headers)
    finish = asyncio.Event()

    class Provider:
        async def astream(self, _):
            yield "Provisional answer [S1]"
            await finish.wait()

    monkeypatch.setattr(llm_service, "get_llm", lambda _: Provider())
    with _connect(http, chat, _issue(http, headers, chat)) as ws:
        ws.send_json({"question": "Synthetic question", "request_id": str(uuid4())})
        assert ws.receive_json()["type"] == "start"
        assert ws.receive_json()["type"] == "delta"
        _revoke_account(mongo, access)
        ws.portal.call(finish.set)
        _assert_websocket_revoked(ws)
    assert mongo.messages.count_documents({"chat_id": chat}) == 0


@pytest.mark.parametrize("revoked", ["account", "chat", "session"])
def test_revocation_after_ticket_issuance_denies_upgrade(isolated_rag, revoked):
    http, mongo = isolated_rag
    headers, access = account(http)
    chat = new_chat(http, headers)
    ticket = _issue(http, headers, chat)
    if revoked == "account":
        _revoke_account(mongo, access)
    elif revoked == "chat":
        assert mongo.chat_sessions.delete_one({"_id": ObjectId(chat)}).deleted_count == 1
    else:
        assert mongo.refresh_sessions.delete_one({"_id": decode_token(access)["sid"]}).deleted_count == 1
        assert http.post(ISSUE, headers=headers, json={"chat_id": chat}).status_code == 401
    _denied(_connect(http, chat, ticket))


def test_deleted_chat_cannot_start_another_socket_turn(isolated_rag):
    http, mongo = isolated_rag
    headers, _ = account(http)
    chat = new_chat(http, headers)
    with _connect(http, chat, _issue(http, headers, chat)) as ws:
        assert mongo.chat_sessions.delete_one({"_id": ObjectId(chat)}).deleted_count == 1
        ws.send_json({"question": "Synthetic question"})
        assert ws.receive_json() == {"type": "error", "content": "Chat session not found"}
    assert mongo.messages.count_documents({"chat_id": chat}) == 0


@pytest.mark.parametrize("monitor", [True, False], ids=["watcher", "delivery-check"])
def test_account_disable_after_commit_starts_finishes_once_without_delivery(isolated_rag, monkeypatch, monitor):
    http, mongo = isolated_rag
    monkeypatch.setattr(tickets, "SESSION_CHECK_INTERVAL", 0.05 if monitor else 300)
    headers, access = account(http)
    chat = new_chat(http, headers)
    upload(http, headers)
    monkeypatch.setattr(llm_service, "get_llm", lambda _: RecordingProvider())
    entered = Event()
    persisted = Event()
    finish = asyncio.Event()
    persist = query_api._persist

    async def hold_commit(*args, **kwargs):
        entered.set()
        await finish.wait()
        response = await persist(*args, **kwargs)
        persisted.set()
        return response

    monkeypatch.setattr(query_api, "_persist", hold_commit)
    body = {"question": QUESTION, "request_id": str(uuid4())}
    with _connect(http, chat, _issue(http, headers, chat)) as ws:
        ws.send_json(body)
        assert ws.receive_json()["type"] == "start"
        assert ws.receive_json()["type"] == "delta"
        assert entered.wait(5)
        try:
            _revoke_account(mongo, access)
            if not monitor:
                ws.portal.call(finish.set)
            _assert_websocket_revoked(ws)
        finally:
            ws.portal.call(finish.set)
        assert persisted.wait(5)
    assert mongo.messages.count_documents({"chat_id": chat}) == 2

    user_id = ObjectId(decode_token(access)["sub"])
    assert mongo.users.update_one({"_id": user_id}, {"$set": {"is_active": True}}).modified_count == 1
    with _connect(http, chat, _issue(http, headers, chat)) as ws:
        ws.send_json(body)
        assert ws.receive_json()["mode"] == "replay"
        assert ws.receive_json()["type"] == "complete"
    assert mongo.messages.count_documents({"chat_id": chat}) == 2


@pytest.mark.parametrize("monitor", [True, False], ids=["watcher", "turn-admission"])
@pytest.mark.parametrize("timeout", [False, True], ids=["exception", "timeout"])
def test_account_store_failure_revokes_socket(isolated_rag, monkeypatch, monitor, timeout):
    http, mongo = isolated_rag
    monkeypatch.setattr(tickets, "SESSION_CHECK_INTERVAL", 0.05 if monitor else 300)
    headers, _ = account(http)
    chat = new_chat(http, headers)
    stopped = Event()

    async def unavailable(_):
        try:
            if timeout:
                await asyncio.Future()
            raise ConnectionFailure(CANARY)
        finally:
            stopped.set()

    with _connect(http, chat, _issue(http, headers, chat)) as ws:
        monkeypatch.setattr(tickets, "STORE_TIMEOUT", 0.5)
        monkeypatch.setattr(tickets, "get_user_by_id", unavailable)
        if not monitor:
            ws.send_json({"question": "Synthetic question"})
        _assert_websocket_revoked(ws)
    assert stopped.wait(2)
    assert mongo.messages.count_documents({"chat_id": chat}) == 0


@pytest.mark.asyncio
async def test_disconnect_racing_authorization_close_finalizes_watcher(monkeypatch):
    started = asyncio.Event()
    stopped = asyncio.Event()
    grant = tickets.TicketGrant("synthetic-user", "synthetic-session", "synthetic-chat", 0)

    async def accept_handshake(_):
        return grant

    async def revoked(_):
        await started.wait()
        return None

    async def watch(_):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    class Socket:
        async def accept(self, *, subprotocol):
            assert subprotocol == tickets.QUERY_PROTOCOL

        async def receive_text(self):
            return '{"question":"Synthetic question"}'

        async def close(self, *, code, reason):
            assert code == 1008
            assert reason == "WebSocket authorization failed"
            raise WebSocketDisconnect(1006)

    monkeypatch.setattr(query_api, "_authorize_websocket", accept_handshake)
    monkeypatch.setattr(tickets, "authorized_user", revoked)
    monkeypatch.setattr(tickets, "wait_until_unauthorized", watch)
    with fail_after(3):
        await query_api.websocket_query(Socket())
    assert stopped.is_set()


def test_refresh_can_issue_new_ticket_without_extending_old_socket(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    monkeypatch.setattr(tickets, "SESSION_CHECK_INTERVAL", 0.05)
    _, tokens = _register(http)
    claims = decode_token(tokens["access_token"])
    short = create_access_token(claims["sub"], timedelta(seconds=60), session_id=claims["sid"])
    expiry = decode_token(short)["exp"]
    headers = _bearer(short)
    chat = new_chat(http, headers)
    with _connect(http, chat, _issue(http, headers, chat)) as ws:
        response = http.post(API + "/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
        assert response.status_code == 200
        fresh = response.json()["access_token"]
        assert decode_token(fresh)["exp"] > expiry
        new_ticket = _issue(http, _bearer(fresh), chat)
        monkeypatch.setattr(tickets, "time", lambda: expiry)
        _assert_websocket_revoked(ws)
    with _connect(http, chat, new_ticket) as ws:
        assert ws.accepted_subprotocol == tickets.QUERY_PROTOCOL


def test_empty_origins_disable_ticket_issuance_and_upgrade(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    headers, _ = account(http)
    chat = new_chat(http, headers)
    ticket = _issue(http, headers, chat)
    monkeypatch.setattr(get_settings(), "ws_allowed_origins", [])
    assert http.post(ISSUE, headers=headers, json={"chat_id": chat}).status_code == 503
    _denied(_connect(http, chat, ticket))


@pytest.mark.parametrize("origin", ["*", "https://example.invalid/path", "wss://example.invalid",
                                    "https://example.invalid?query", "https://example.invalid:invalid"])
def test_invalid_websocket_origins_are_rejected(origin):
    with pytest.raises(ValidationError, match="ws_allowed_origins"):
        Settings(secret_key=CANARY * 2, ws_allowed_origins=[origin])


@pytest.mark.parametrize("ttl", [0, 1, 60, 61])
def test_websocket_ticket_ttl_configuration_bounds(ttl):
    if 1 <= ttl <= 60:
        assert Settings(secret_key=CANARY * 2, ws_ticket_ttl_seconds=ttl).ws_ticket_ttl_seconds == ttl
    else:
        with pytest.raises(ValidationError, match="ws_ticket_ttl_seconds"):
            Settings(secret_key=CANARY * 2, ws_ticket_ttl_seconds=ttl)


def test_ticket_expiry_is_capped_by_access_token(isolated_rag, monkeypatch):
    http, mongo = isolated_rag
    monkeypatch.setattr(get_settings(), "ws_ticket_ttl_seconds", 60)
    headers, access = account(http)
    chat = new_chat(http, headers)
    claims = decode_token(access)
    short = create_access_token(claims["sub"], timedelta(seconds=30), session_id=claims["sid"])
    expires = datetime.fromtimestamp(decode_token(short)["exp"], timezone.utc)
    response = http.post(ISSUE, headers=_bearer(short), json={"chat_id": chat})
    assert response.status_code == 201
    assert datetime.fromisoformat(response.json()["expires_at"]) == expires
    stored = mongo.websocket_tickets.find_one({"chat_id": chat})
    assert stored["expires_at"].replace(tzinfo=timezone.utc) == expires


def test_ticket_issuance_quota_resets_at_window_boundary(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    headers, _ = account(http)
    chat = new_chat(http, headers)
    start = datetime.now(timezone.utc).replace(second=59, microsecond=0)

    class Clock(datetime):
        current = start

        @classmethod
        def now(cls, tz):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(tickets, "datetime", Clock)
    monkeypatch.setattr(tickets, "ISSUANCE_LIMIT", 1)
    _issue(http, headers, chat)
    assert http.post(ISSUE, headers=headers, json={"chat_id": chat}).status_code == 429
    Clock.current += timedelta(seconds=1)
    _issue(http, headers, chat)


def test_websocket_credentials_redacted_from_uvicorn_records(caplog):
    with caplog.at_level(logging.DEBUG):
        path = f"{CONNECT}?token={CANARY}"
        logging.getLogger("uvicorn.error").info('WebSocket %s [denied]', path)
        logging.getLogger("uvicorn.access").info('%s %s %s %s %s', "local", "GET", path, "1.1", 403)
        logging.getLogger("uvicorn.error").debug("Sec-WebSocket-Protocol: %s", tickets.TICKET_PREFIX + CANARY)
        logging.getLogger("uvicorn.asgi").debug("ASGI Started %s", {
            "type": "websocket", "path": CONNECT, "query_string": CANARY.encode(),
            "subprotocols": [tickets.QUERY_PROTOCOL, tickets.TICKET_PREFIX + CANARY],
        })
        try:
            raise ValueError("Sec-WebSocket-Protocol: " + tickets.TICKET_PREFIX + CANARY)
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
        "subprotocols": [tickets.QUERY_PROTOCOL, tickets.TICKET_PREFIX + CANARY],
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


@pytest.mark.asyncio
async def test_disconnect_finalizes_watcher_under_caller_cancellation(monkeypatch):
    watcher_started = asyncio.Event()
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    cleanup_finished = asyncio.Event()
    disconnect_scope = CancelScope()

    async def watch(_grant):
        watcher_started.set()
        try:
            await asyncio.Future()
        finally:
            cleanup_started.set()
            await release_cleanup.wait()
            cleanup_finished.set()

    async def authorize(_socket):
        return object()

    class Socket:
        async def accept(self, *, subprotocol):
            assert subprotocol == tickets.QUERY_PROTOCOL

        async def receive_text(self):
            await watcher_started.wait()
            raise WebSocketDisconnect(1000)

    monkeypatch.setattr(query_api, "_authorize_websocket", authorize)
    monkeypatch.setattr(tickets, "wait_until_unauthorized", watch)

    async def connection():
        with disconnect_scope:
            await query_api.websocket_query(Socket())
            # Deliver caller cancellation deferred by the socket's task cleanup.
            await checkpoint()

    with fail_after(3):
        async with asyncio.TaskGroup() as tasks:
            connection_task = tasks.create_task(connection())
            await cleanup_started.wait()
            disconnect_scope.cancel()
            release_cleanup.set()

    assert not connection_task.cancelled()
    assert cleanup_finished.is_set()
    assert disconnect_scope.cancelled_caught
