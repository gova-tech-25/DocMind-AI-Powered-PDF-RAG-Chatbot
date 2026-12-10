"""Synthetic resource contracts; no anonymous production storage migration."""

import asyncio
from dataclasses import FrozenInstanceError, asdict, fields, replace
from datetime import timedelta
from functools import partial
from pathlib import Path
import secrets
import sqlite3
from types import SimpleNamespace

from fastapi import APIRouter, Depends, FastAPI, HTTPException, UploadFile
import pytest

from app.core.admission import RequestBodyLimitMiddleware, UploadAdmission, UploadRoute
from app.ownership import (AuthorizedSelection, JobKind, OwnedResource, OwnerContext, OwnerType,
                           ResourceKey, ResourceKind, _issue_owner, authorize_listing, authorize_resource, authorize_selection,
                           job_namespace, namespace, owner_directory, owner_metadata, pdf_path,
                           resource_key, vector_filter)
from app.sessions.authorization import (SessionAuthorizer, authorize_session_upload, require_account_owner,
                                         require_session_owner)
from app.sessions.http import CSRF_HEADER, HTTPS_COOKIE, csrf_token
from app.services.auth_service import create_access_token
from test_anonymous_session_api import api, create, mutation_headers, ORIGIN
from test_request_admission import BODY, TYPE, PATH


def run(api, fn, *args, **kwargs):
    return api.http.portal.call(partial(fn, *args, **kwargs))


@pytest.fixture
def owners(api, tmp_path):
    first, ca = create(api)
    api.http.cookies.clear()
    second, cb = create(api)
    auth = SessionAuthorizer(api.app.state.anonymous_sessions, api.settings)
    async def identity(credential):
        session = await api.app.state.anonymous_sessions.lookup_active(credential)
        return _issue_owner(OwnerType.SESSION, session.owner_id, session.expires_at)
    a, b = run(api, identity, ca), run(api, identity, cb)
    path = tmp_path / "synthetic-resources.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE resources(owner_type TEXT, owner_id TEXT, kind TEXT, resource_id TEXT, namespace TEXT, state TEXT, retrievable INTEGER, PRIMARY KEY(owner_type,owner_id,kind,resource_id))")
    queries = []
    def put(owner, identifier, *, kind=ResourceKind.DOCUMENT, state="ready", retrievable=True):
        key = resource_key(owner, kind, identifier, clock=api.clock)
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO resources VALUES(?,?,?,?,?,?,?)", (key.owner_type.value, key.owner_id,
                       key.kind.value, key.resource_id, key.namespace, state, retrievable))
        return OwnedResource(key, state, retrievable)
    async def lookup(key):
        queries.append(key)
        def read():
            with sqlite3.connect(path) as db:
                row = db.execute("SELECT state,retrievable FROM resources WHERE owner_type=? AND owner_id=? AND kind=? AND resource_id=? AND namespace=?",
                                 (key.owner_type.value, key.owner_id, key.kind.value, key.resource_id, key.namespace)).fetchone()
            return OwnedResource(key, row[0], bool(row[1])) if row else None
        return await asyncio.to_thread(read)
    yield SimpleNamespace(a=a, b=b, ca=ca, cb=cb, first=first, second=second,
                          auth=auth, lookup=lookup, put=put, queries=queries)


@pytest.fixture
def protected(api):
    @api.app.get("/fixture/owner")
    async def get_owner(owner: OwnerContext = Depends(require_session_owner)):
        return {"authorized": True}
    @api.app.post("/fixture/owner")
    async def mutate(payload: dict, owner: OwnerContext = Depends(require_session_owner)):
        return {"authorized": True}
    @api.app.get("/fixture/account")
    async def get_account(owner: OwnerContext = Depends(require_account_owner)):
        return {"owner_type": owner.owner_type.value}
    return api


def headers(credential, *, csrf=None):
    result = {"Origin": ORIGIN, "Cookie": HTTPS_COOKIE + "=" + credential}
    if csrf is not None:
        result[CSRF_HEADER] = csrf
    return result


def test_valid_authorization_context_minimal_immutable_and_passive(api, protected, owners):
    assert api.http.get("/fixture/owner", headers=headers(owners.ca)).status_code == 200
    assert {f.name for f in fields(owners.a)} == {"owner_type", "owner_id", "authorized_until"}
    text = repr(asdict(owners.a))
    assert owners.ca not in text and owners.first.json()["csrf_token"] not in text
    with pytest.raises(FrozenInstanceError):
        owners.a.owner_id = owners.b.owner_id
    with pytest.raises(TypeError):
        OwnerContext(owner_type=OwnerType.SESSION, owner_id=owners.b.owner_id)
    api.clock.advance(9)
    assert api.http.get("/fixture/owner", headers=headers(owners.ca)).status_code == 200
    assert api.http.get("/api/v1/session", headers=headers(owners.ca)).json() == owners.first.json()


@pytest.mark.parametrize("credential", [None, "bad", "A" * 43, "eyJ.invalid.jwt"])
def test_missing_invalid_credentials_fail_without_creation_or_renewal(api, protected, owners, credential):
    response = api.http.get("/fixture/owner", headers=headers(credential or ""))
    assert response.status_code == 401
    assert api.http.get("/api/v1/session", headers=headers(owners.ca)).json() == owners.first.json()
    with sqlite3.connect(api.repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 2


@pytest.mark.parametrize("terminal", ["expire", "revoke"])
def test_terminal_sessions_and_context_revalidation_fail(api, protected, owners, terminal):
    if terminal == "expire":
        api.clock.advance(3600)
    else:
        run(api, api.app.state.anonymous_sessions.revoke, owners.ca)
    assert api.http.get("/fixture/owner", headers=headers(owners.ca)).status_code == 401
    with pytest.raises(HTTPException) as caught:
        run(api, owners.auth.revalidate, owners.a)
    assert caught.value.status_code == 401


def test_database_failure_fails_closed(api, protected, owners):
    run(api, api.repo.close)
    assert api.http.get("/fixture/owner", headers=headers(owners.ca)).status_code == 503
    with pytest.raises(HTTPException) as caught:
        run(api, owners.auth.revalidate, owners.a)
    assert caught.value.status_code == 503 and owners.ca not in str(caught.value)
    run(api, api.repo.initialize)


def test_unsafe_method_cannot_opt_out_of_csrf(api, owners):
    from starlette.requests import Request
    request = Request({"type":"http", "method":"POST", "scheme":"https", "path":"/fixture", "root_path":"",
                       "query_string":b"", "headers":[(b"host",b"testserver"),(b"origin",ORIGIN.encode()),
                       (b"cookie",(HTTPS_COOKIE+'='+owners.ca).encode())],"client":("127.0.0.1",123),
                       "server":("testserver",443),"app":api.app})
    with pytest.raises(HTTPException) as caught:
        run(api, owners.auth.authorize, request, mutation=False)
    assert caught.value.status_code == 403


def test_client_owner_spoofing_is_ignored_and_cannot_change_context(api, protected, owners):
    malicious = {**headers(owners.ca, csrf=owners.first.json()["csrf_token"]),
                 "X-Owner-Id": owners.b.owner_id, "X-Owner-Type": "account"}
    assert api.http.get("/fixture/owner?owner_id=" + owners.b.owner_id, headers=malicious).status_code == 200
    assert api.http.post("/fixture/owner", headers=malicious, json={"owner_id": owners.b.owner_id, "owner_type": "account"}).status_code == 200
    own = owners.put(owners.a, "same-id")
    owners.put(owners.b, "same-id")
    result = run(api, authorize_resource, owners.a, ResourceKind.DOCUMENT, "same-id", owners.lookup,
                 revalidate=owners.auth.revalidate, clock=api.clock)
    assert result == own and all(q.owner_id == owners.a.owner_id for q in owners.queries)


@pytest.mark.parametrize("kind", list(ResourceKind))
def test_same_owner_scoped_resource_lookup(api, owners, kind):
    record = owners.put(owners.a, "resource", kind=kind)
    assert run(api, authorize_resource, owners.a, kind, "resource", owners.lookup,
               revalidate=owners.auth.revalidate, clock=api.clock) == record
    assert owners.queries[-1] == record.key


def test_other_owner_unknown_and_bad_namespace_have_identical_not_found(api, owners):
    other = owners.put(owners.b, "private")
    errors = []
    for identifier in ["private", "unknown"]:
        with pytest.raises(HTTPException) as caught:
            run(api, authorize_resource, owners.a, ResourceKind.DOCUMENT, identifier, owners.lookup,
                revalidate=owners.auth.revalidate, clock=api.clock)
        errors.append((caught.value.status_code, caught.value.detail))
    assert errors[0] == errors[1] and errors[0][0] == 404
    async def leaking_adapter(key):
        return other
    with pytest.raises(HTTPException) as caught:
        run(api, authorize_resource, owners.a, ResourceKind.DOCUMENT, "private", leaking_adapter,
            revalidate=owners.auth.revalidate, clock=api.clock)
    assert caught.value.detail == errors[0][1] and owners.b.owner_id not in str(caught.value)


def test_resource_store_failure_safe_and_revalidation_cannot_substitute_owner(api, owners):
    async def unavailable(key):
        raise OSError("synthetic private resource path")
    with pytest.raises(HTTPException) as caught:
        run(api, authorize_resource, owners.a, ResourceKind.DOCUMENT, "doc", unavailable,
            revalidate=owners.auth.revalidate, clock=api.clock)
    assert caught.value.status_code == 503 and "private resource path" not in str(caught.value)
    async def wrong(owner):
        return owners.b
    with pytest.raises(HTTPException) as caught:
        run(api, authorize_resource, owners.a, ResourceKind.DOCUMENT, "doc", owners.lookup,
            revalidate=wrong, clock=api.clock)
    assert caught.value.status_code == 401


def test_revocation_during_scoped_lookup_denies_delivery(api, owners):
    record = owners.put(owners.a, "doc")
    async def revoke_during_lookup(key):
        await api.app.state.anonymous_sessions.revoke(owners.ca)
        return record
    with pytest.raises(HTTPException) as caught:
        run(api, authorize_resource, owners.a, ResourceKind.DOCUMENT, "doc", revoke_during_lookup,
            revalidate=owners.auth.revalidate, clock=api.clock)
    assert caught.value.status_code == 401


def test_revalidation_observes_external_renewal_without_renewing_itself(api, owners):
    api.clock.advance(3599)
    renewed = run(api, api.app.state.anonymous_sessions.renew_for_activity, owners.ca)
    api.clock.advance(2)
    current = run(api, owners.auth.revalidate, owners.a)
    assert current.authorized_until == renewed.expires_at
    assert run(api, api.app.state.anonymous_sessions.lookup_active, owners.ca).last_activity_at == renewed.last_activity_at


def test_old_context_deadline_cannot_authorize_namespace_without_refresh(api, owners):
    api.clock.advance(3600)
    with pytest.raises(HTTPException) as caught:
        namespace(owners.a, ResourceKind.DOCUMENT, clock=api.clock)
    assert caught.value.status_code == 401


def test_listing_requires_scoped_adapter_and_rejects_foreign_results(api, owners):
    record = owners.put(owners.a, "mine")
    other = owners.put(owners.b, "foreign")
    calls = []
    async def scoped(scope, limit):
        calls.append((scope, limit))
        return [record]
    assert run(api, authorize_listing, owners.a, ResourceKind.DOCUMENT, scoped,
               revalidate=owners.auth.revalidate, clock=api.clock, limit=10) == (record,)
    assert calls[0][0].owner_id == owners.a.owner_id and calls[0][1] == 10
    async def leaking(scope, limit):return [record, other]
    with pytest.raises(HTTPException) as caught:
        run(api, authorize_listing, owners.a, ResourceKind.DOCUMENT, leaking,
            revalidate=owners.auth.revalidate, clock=api.clock)
    assert caught.value.status_code == 404


def test_identical_ids_across_owner_types_are_distinct_and_context_cannot_be_dict(api, owners, tmp_path):
    account = _issue_owner(OwnerType.ACCOUNT, owners.a.owner_id, owners.a.authorized_until)
    assert namespace(account, ResourceKind.DOCUMENT) != namespace(owners.a, ResourceKind.DOCUMENT)
    assert owner_directory(account, tmp_path) != owner_directory(owners.a, tmp_path)
    assert resource_key(account, ResourceKind.DOCUMENT, "doc") != resource_key(owners.a, ResourceKind.DOCUMENT, "doc")
    assert job_namespace(account, JobKind.CLEANUP) != job_namespace(owners.a, JobKind.CLEANUP)
    with pytest.raises(HTTPException):
        namespace(asdict(owners.a), ResourceKind.DOCUMENT)
    with pytest.raises(HTTPException):
        run(api, owners.auth.revalidate, account)


@pytest.mark.parametrize("identifier", ["../doc", "..", "/root", "C:\\other", "a/b", "a%2fb", "x" * 129])
def test_resource_ids_cannot_traverse_paths(api, owners, identifier):
    with pytest.raises(HTTPException) as caught:
        resource_key(owners.a, ResourceKind.DOCUMENT, identifier)
    assert caught.value.status_code == 404


def test_safe_filesystem_paths_and_symlink_rejection(api, owners, tmp_path):
    record = owners.put(owners.a, "CON")  # Stored filename is hashed, not a Windows reserved name.
    path = pdf_path(owners.a, tmp_path, record)
    assert path.is_relative_to(tmp_path) and path.name != "CON.pdf"
    assert owners.ca not in str(path) and owners.a.owner_id not in str(path)
    with pytest.raises(HTTPException):
        pdf_path(owners.b, tmp_path, record)
    directory = owner_directory(owners.a, tmp_path)
    directory.parent.mkdir(parents=True)
    directory.symlink_to(tmp_path / "outside", target_is_directory=True)
    with pytest.raises(ValueError, match="Unsafe"):
        owner_directory(owners.a, tmp_path)


@pytest.mark.parametrize("identifiers", [[], None, "all", ["a", "a"], [None], ["a"] * 101])
def test_invalid_selections_never_broaden_scope(api, owners, identifiers):
    with pytest.raises(HTTPException) as caught:
        run(api, authorize_selection, owners.a, identifiers, owners.lookup,
            revalidate=owners.auth.revalidate, clock=api.clock)
    assert caught.value.status_code == 422 and owners.queries == []
    with pytest.raises(HTTPException):
        vector_filter(owners.a, None)


@pytest.mark.parametrize("state,retrievable", [("deleted", True), ("processing", True), ("error", True), ("ready", False)])
def test_selection_requires_owned_ready_available_records(api, owners, state, retrievable):
    owners.put(owners.a, "doc", state=state, retrievable=retrievable)
    with pytest.raises(HTTPException) as caught:
        run(api, authorize_selection, owners.a, ["doc"], owners.lookup,
            revalidate=owners.auth.revalidate, clock=api.clock)
    assert caught.value.status_code == 404


@pytest.mark.parametrize("identifier", ["unknown", "foreign"])
def test_selection_unknown_and_foreign_ids_reject_whole_selection(api, owners, identifier):
    owners.put(owners.a, "mine")
    owners.put(owners.b, "foreign")
    with pytest.raises(HTTPException) as caught:
        run(api, authorize_selection, owners.a, ["mine", identifier], owners.lookup,
            revalidate=owners.auth.revalidate, clock=api.clock)
    assert caught.value.status_code == 404 and all(q.owner_id == owners.a.owner_id for q in owners.queries)


def test_actual_chroma_namespace_and_metadata_filter_compatibility(api, owners, tmp_path):
    import chromadb
    owners.put(owners.a, "doc")
    selected = run(api, authorize_selection, owners.a, ["doc"], owners.lookup,
                   revalidate=owners.auth.revalidate, clock=api.clock)
    client = chromadb.PersistentClient(path=str(tmp_path / "chroma"))
    a = client.create_collection(namespace(owners.a, ResourceKind.DOCUMENT), embedding_function=None)
    b = client.create_collection(namespace(owners.b, ResourceKind.DOCUMENT), embedding_function=None)
    a.add(ids=["mine", "wrong-owner"], embeddings=[[1.0, 0.0], [0.0, 1.0]], documents=["synthetic A", "synthetic B"],
          metadatas=[{**owner_metadata(owners.a), "document_id": "doc"}, {**owner_metadata(owners.b), "document_id": "doc"}])
    b.add(ids=["other"], embeddings=[[1.0, 0.0]], documents=["synthetic B"], metadatas=[{**owner_metadata(owners.b), "document_id": "doc"}])
    result = a.query(query_embeddings=[[1.0, 0.0]], n_results=2, where=vector_filter(owners.a, selected))
    assert result["ids"] == [["mine"]] and a.name != b.name
    with pytest.raises(HTTPException):
        vector_filter(owners.b, selected)
    with pytest.raises(TypeError):
        AuthorizedSelection(owner_type=OwnerType.SESSION, document_ids=("doc",))


def test_route_specific_account_anonymous_separation(api, protected, owners, monkeypatch):
    from app.core import security
    identifier = "507f1f77bcf86cd799439011"
    async def user(user_id):
        return SimpleNamespace(id=identifier, is_active=True) if user_id == identifier else None
    monkeypatch.setattr(security, "get_user_by_id", user)
    jwt = create_access_token(identifier)
    both = {**headers(owners.ca), "Authorization": "Bearer " + jwt}
    assert api.http.get("/fixture/account", headers=both).json() == {"owner_type": "account"}
    assert api.http.get("/fixture/owner", headers=both).status_code == 400
    assert api.http.get("/fixture/account", headers=headers(owners.ca)).status_code == 401
    assert api.http.get("/fixture/account", headers={**headers(owners.ca), "Authorization": "Bearer invalid"}).status_code == 401
    assert api.http.get("/fixture/account", headers={**headers("invalid"), "Authorization": "Bearer " + jwt}).status_code == 200
    assert api.http.get("/fixture/owner", headers={"Origin": ORIGIN, "Authorization": "Bearer " + jwt}).status_code == 400


def test_account_revalidation_cannot_switch_owner_or_accept_session_context(api, owners, monkeypatch):
    from fastapi.security import HTTPAuthorizationCredentials
    from app.core import security
    from app.sessions.authorization import require_account_owner, revalidate_account_owner
    a, b = "507f1f77bcf86cd799439011", "507f1f77bcf86cd799439012"
    async def user(identifier):return SimpleNamespace(id=identifier, is_active=True)
    monkeypatch.setattr(security, "get_user_by_id", user)
    ca = HTTPAuthorizationCredentials(scheme="Bearer", credentials=create_access_token(a))
    cb = HTTPAuthorizationCredentials(scheme="Bearer", credentials=create_access_token(b))
    verified = run(api, security.get_current_user, ca)
    context = run(api, require_account_owner, user=verified, credentials=ca)
    assert run(api, revalidate_account_owner, context, ca).owner_id == a
    for owner, credential in [(context, cb), (owners.a, ca)]:
        with pytest.raises(HTTPException) as caught:
            run(api, revalidate_account_owner, owner, credential)
        assert caught.value.status_code == 401


def upload_app(api, monkeypatch):
    app = FastAPI()
    app.state.anonymous_sessions = api.app.state.anonymous_sessions
    settings = api.settings.model_copy(update={"single_upload_body_bytes": 1024, "json_body_bytes": 4096})
    app.state.upload_admission = UploadAdmission(settings, authorize=authorize_session_upload)
    app.add_middleware(RequestBodyLimitMiddleware, settings=settings)
    router = APIRouter(route_class=UploadRoute)
    processed = []
    @router.post(PATH)
    async def upload(file: UploadFile, owner: OwnerContext = Depends(require_session_owner)):
        processed.append(owner.owner_id)
        return {"ok": True}
    app.include_router(router)
    return app, processed


async def invoke_upload(app, head, *, receive=None):
    reads = 0
    sent = []
    async def read():
        nonlocal reads
        reads += 1
        return await receive() if receive else {"type": "http.request", "body": BODY, "more_body": False}
    async def send(event):sent.append(event)
    scope = {"type":"http", "asgi":{"version":"3.0","spec_version":"2.4"}, "http_version":"1.1",
             "method":"POST","scheme":"https","path":PATH,"raw_path":PATH.encode(),"root_path":"","query_string":b"",
             "headers":[(b"host",b"testserver"),TYPE,*[(k.lower().encode(),v.encode()) for k,v in head.items()]],
             "client":("127.0.0.1",123),"server":("testserver",443)}
    async with asyncio.timeout(5):await app(scope,read,send)
    return next(e['status'] for e in sent if e['type']=='http.response.start'),reads


@pytest.mark.parametrize("failure,status", [("missing",401),("csrf",403),("oversize",413)])
def test_anonymous_upload_early_rejection_before_any_body_consumption(api, owners, monkeypatch, failure, status):
    app, processed = upload_app(api, monkeypatch)
    head = headers(owners.ca, csrf=owners.first.json()["csrf_token"])
    if failure == "missing":head.pop("Cookie")
    elif failure == "csrf":head[CSRF_HEADER] = "invalid"
    else:head["Content-Length"] = "1025"
    assert run(api, invoke_upload, app, head) == (status,0) and not processed


@pytest.mark.parametrize("terminal", ["revoke", "expire"])
def test_upload_post_body_revalidation_rejects_lost_authorization(api, owners, monkeypatch, terminal):
    app, processed = upload_app(api, monkeypatch)
    async def receive():
        if terminal == "revoke":await api.app.state.anonymous_sessions.revoke(owners.ca)
        else:api.clock.advance(3600)
        return {"type":"http.request","body":BODY,"more_body":False}
    result = run(api, invoke_upload, app, headers(owners.ca,csrf=owners.first.json()["csrf_token"]),receive=receive)
    assert result[0] == 401 and not processed
    with app.state.upload_admission.claim(),app.state.upload_admission.claim():pass


def test_upload_concurrency_and_success_recover_capacity(api, owners, monkeypatch):
    app, processed = upload_app(api, monkeypatch)
    head = headers(owners.ca, csrf=owners.first.json()["csrf_token"])
    async def scenario():
        entered, release = asyncio.Queue(), asyncio.Event()
        async def receive():
            await entered.put(True);await release.wait()
            return {"type":"http.request","body":BODY,"more_body":False}
        tasks=[asyncio.create_task(invoke_upload(app,head,receive=receive)) for _ in range(2)]
        try:
            for _ in tasks:await asyncio.wait_for(entered.get(),2)
            assert await invoke_upload(app,head)==(503,0)
        finally:release.set()
        assert all(result[0]==200 for result in await asyncio.gather(*tasks))
        assert (await invoke_upload(app,head))[0]==200
    run(api,scenario)
    assert len(processed)==3
