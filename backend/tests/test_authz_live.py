"""End-to-end authorization tests against a live stack.

Needs: backend + MongoDB/Redis running (docker compose up), fixture PDF at
tests/fixtures/eval_handbook.pdf. No LLM key needed except for tests marked
`needs_llm` (answer-text assertions); all ownership checks run before any
LLM call, so cross-user query/stream tests work without keys.

Run:  BACKEND_URL=http://localhost:8000 pytest tests/test_authz_live.py -q
Skips cleanly when the server is unreachable.
"""

import os
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

BASE_URL = os.environ.get("BACKEND_URL", "http://localhost:8000").rstrip("/")
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "eval_handbook.pdf"


def _client():
    return httpx.Client(base_url=BASE_URL, timeout=30.0)


def _server_up():
    try:
        r = httpx.get(BASE_URL + "/api/v1/health/", timeout=3.0)
        return r.status_code == 200
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _server_up(), reason="live backend not running")


@pytest.fixture(scope="module")
def users():
    """Register two users; return {email: (access, refresh)}."""
    out = {}
    with _client() as c:
        for who in ("aaa", "bbb"):
            email = f"authz-{who}-{int(time.time())}@example.com"
            r = c.post("/api/v1/auth/register",
                       json={"email": email, "password": "AuthzPass123!"})
            assert r.status_code == 201, r.text
            body = r.json()
            out[who] = (body["access_token"], body["refresh_token"])
    return out


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def b_chat(users):
    with _client() as c:
        r = c.post("/api/v1/chats/", json={"title": "B SECRET CHAT 9f8e"},
                   headers=_auth(users["bbb"][0]))
        assert r.status_code == 201, r.text
        return r.json()


@pytest.fixture(scope="module")
def b_doc(users):
    """Upload fixture as B; skip dependents if processing can't complete."""
    return _upload_handbook(users["bbb"][0])


def _upload_handbook(token):
    import httpx as _httpx

    with _client() as c:
        with open(FIXTURE, "rb") as f:
            # First upload in a fresh server also downloads/loads the embedding
            # model (~minutes on CPU); allow ample time.
            r = c.post("/api/v1/documents/upload",
                       files={"file": ("eval_handbook.pdf", f, "application/pdf")},
                       headers=_auth(token), timeout=600.0)
        if r.status_code != 201:
            pytest.skip(f"fixture upload unavailable: {r.status_code} {r.text[:200]}")
        doc_id = r.json()["id"]
        ready = None
        for _ in range(60):
            try:
                r = c.get(f"/api/v1/documents/{doc_id}", headers=_auth(token))
                ready = r.json().get("status") in ("ready", "error")
                if ready:
                    break
            except _httpx.ReadTimeout:
                pass  # server busy embedding; keep polling
            time.sleep(5)
        if not ready or r.json().get("status") != "ready":
            pytest.skip("fixture never became ready (embeddings unavailable?)")
        return r.json()


def _assert_no_leak(resp, secrets):
    body = resp.text
    for s in secrets:
        assert s not in body, f"private content leaked: {s!r} in {body[:300]!r}"


def test_unauthenticated_chat_list_rejected():
    with _client() as c:
        r = c.get("/api/v1/chats/")
        assert r.status_code == 401


def test_cross_user_chat_hidden(users, b_chat):
    secret = b_chat["title"]
    with _client() as c:
        h = _auth(users["aaa"][0])
        for method, path, kwargs in [
            ("GET", f"/api/v1/chats/{b_chat['id']}", {}),
            ("PATCH", f"/api/v1/chats/{b_chat['id']}", {"json": {"title": "hijack"}}),
            ("DELETE", f"/api/v1/chats/{b_chat['id']}", {}),
            ("GET", f"/api/v1/chats/{b_chat['id']}/messages", {}),
        ]:
            r = c.request(method, path, headers=h, **kwargs)
            assert r.status_code == 404, (method, path, r.status_code, r.text[:200])
            _assert_no_leak(r, [secret, b_chat["id"]])


def test_nonexistent_chat_is_404(users):
    with _client() as c:
        h = _auth(users["aaa"][0])
        r = c.get("/api/v1/chats/000000000000000000000000", headers=h)
        assert r.status_code == 404, (r.status_code, r.text[:200])


def test_cross_user_query_rejected_before_llm(users, b_chat):
    with _client() as c:
        r = c.post("/api/v1/query/", json={"question": "hi", "chat_id": b_chat["id"]},
                   headers=_auth(users["aaa"][0]))
        assert r.status_code == 404, r.text
        _assert_no_leak(r, [b_chat["title"]])


def test_cross_user_stream_rejected(users, b_chat):
    with _client() as c, c.stream(
        "POST", "/api/v1/query/stream",
        json={"question": "hi", "chat_id": b_chat["id"]},
        headers=_auth(users["aaa"][0]),
    ) as r:
        first = ""
        for line in r.iter_lines():
            if line.startswith("data:"):
                first = line
                break
        assert "Chat session not found" in first, first
        assert b_chat["title"] not in first


def test_malformed_ids_are_404(users):
    with _client() as c:
        h = _auth(users["aaa"][0])
        assert c.get("/api/v1/chats/!!!", headers=h).status_code == 404
        assert c.get("/api/v1/documents/!!!", headers=h).status_code == 404


def test_cross_user_document_hidden(users, b_doc):
    with _client() as c:
        h = _auth(users["aaa"][0])
        path = f"/api/v1/documents/{b_doc['id']}"
        for method, target in [("GET", path), ("DELETE", path), ("POST", f"{path}/reprocess")]:
            r = c.request(method, target, headers=h)
            assert r.status_code == 404, (method, r.status_code, r.text[:200])
            _assert_no_leak(r, [b_doc["id"], b_doc["original_filename"]])


def test_other_users_documents_do_not_supply_query_context(users, b_doc):
    with _client() as c:
        r = c.post(
            "/api/v1/query/q",
            json={"question": "Where is the company headquartered?"},
            headers=_auth(users["aaa"][0]),
        )
        assert r.status_code == 400, r.text
        _assert_no_leak(r, [b_doc["original_filename"], "400 Market Street"])


def test_owner_can_read_chat_and_public_document_metadata(users, b_chat, b_doc):
    with _client() as c:
        h = _auth(users["bbb"][0])
        chat = c.get(f"/api/v1/chats/{b_chat['id']}", headers=h)
        assert chat.status_code == 200 and chat.json()["title"] == b_chat["title"]
        doc = c.get(f"/api/v1/documents/{b_doc['id']}", headers=h)
        assert doc.status_code == 200 and doc.json()["original_filename"] == "eval_handbook.pdf"
        assert {"filename", "storage_path", "vectorstore_collection"}.isdisjoint(doc.json())


def test_deleted_document_cannot_supply_future_query_context():
    with _client() as c:
        r = c.post(
            "/api/v1/auth/register",
            json={"email": f"authz-delete-{uuid4().hex}@example.com", "password": "AuthzPass123!"},
        )
        assert r.status_code == 201, r.text
        token = r.json()["access_token"]
        doc = _upload_handbook(token)
        path = f"/api/v1/documents/{doc['id']}"
        assert c.delete(path, headers=_auth(token)).status_code == 204
        assert c.get(path, headers=_auth(token)).status_code == 404
        r = c.post("/api/v1/query/q", json={"question": "Where is headquarters?"}, headers=_auth(token))
        assert r.status_code == 400, r.text
        _assert_no_leak(r, ["eval_handbook.pdf", "400 Market Street"])


def test_invalid_upload_rejected(users):
    with _client() as c:
        h = _auth(users["aaa"][0])
        r = c.post("/api/v1/documents/upload",
                   files={"file": ("evil.exe", b"MZ...", "application/octet-stream")},
                   headers=h)
        assert r.status_code == 400, r.status_code
        r = c.post("/api/v1/documents/upload",
                   files={"file": ("", b"%PDF-1.4", "application/pdf")},
                   headers=h)
        # Empty filename never reaches the endpoint: FastAPI request
        # validation rejects it with 422. Either way it is rejected.
        assert r.status_code in (400, 422), r.status_code


def test_wrong_token_type_rejected(users):
    access, _ = users["aaa"]
    with _client() as c:
        r = c.post("/api/v1/auth/refresh", json={"refresh_token": access})
        assert r.status_code == 401, r.status_code
        r = c.post("/api/v1/auth/refresh", json={"refresh_token": "garbage"})
        assert r.status_code == 401, r.status_code
