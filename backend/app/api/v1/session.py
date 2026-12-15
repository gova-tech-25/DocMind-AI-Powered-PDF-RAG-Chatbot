"""Anonymous cookie lifecycle API; never grants account-resource access."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from app.config import get_settings
from app.research.runtime import observed_route, report_admitted, report_rejection
from app.sessions.http import (clear_cookie, cookie_credential, csrf_token, error, issue_cookie,
                               require_csrf, require_empty_body)
from app.sessions.repository import SessionCapacityReached, SessionCollision, SessionStoreUnavailable


class SessionView(BaseModel):
    status: Literal["active"] = "active"
    expires_at: datetime
    csrf_token: str = Field(repr=False)


class SessionRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def guarded(request: Request):
            try:
                with request.app.state.session_http_admission.claim():
                    report_admitted()
                    await require_empty_body(request)
                    return await original(request)
            except (SessionStoreUnavailable, SessionCollision):
                exc = error(503, "session_store_unavailable", "Session storage is temporarily unavailable.", retry=1)
            except SessionCapacityReached:
                exc = error(503, "session_capacity", "Session capacity is full.", retry=60)
            except ClientDisconnect:
                exc = error(400, "session_disconnected", "Session request was disconnected.")
            except HTTPException as failure:
                exc = failure
            except Exception:
                exc = error(500, "session_internal", "Session operation failed.")
            report_rejection(exc)
            response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
            if isinstance(exc.detail, dict) and exc.detail.get("code") in {"session_invalid", "ambiguous_session_cookie"}:
                clear_cookie(response)
            return response
        return observed_route(guarded, "session")


router = APIRouter(route_class=SessionRoute)


def active_response(request: Request, session, credential: str, *, status: int = 200):
    view = SessionView(expires_at=session.expires_at, csrf_token=csrf_token(get_settings(), credential))
    return JSONResponse(jsonable_encoder(view), status_code=status)


def required_credential(request: Request) -> str:
    credential = cookie_credential(request)
    if credential is None:
        raise error(401, "session_invalid", "No active anonymous session.")
    return credential


@router.post("", response_model=SessionView, status_code=201, responses={200: {"model": SessionView}})
async def create_session(request: Request):
    credential = cookie_credential(request)
    service = request.app.state.anonymous_sessions
    if credential is not None:
        session = await service.lookup_active(credential)
        if session is None:
            raise error(401, "session_invalid", "No active anonymous session.")
        require_csrf(request, get_settings(), credential)
        return active_response(request, session, credential)
    request.app.state.session_http_admission.creations.consume("session_creation_rate")
    settings = get_settings()
    created = await service.create(max_records=settings.anonymous_session_max_records,
                                   max_active=settings.global_max_active_sessions)
    response = active_response(request, created.session, created.credential, status=201)
    issue_cookie(response, request, created.credential)
    return response


@router.get("", response_model=SessionView)
async def restore_session(request: Request):
    credential = required_credential(request)
    session = await request.app.state.anonymous_sessions.lookup_active(credential)
    if session is None:
        raise error(401, "session_invalid", "No active anonymous session.")
    return active_response(request, session, credential)


@router.post("/activity", response_model=SessionView)
async def session_activity(request: Request):
    credential = required_credential(request)
    require_csrf(request, get_settings(), credential)
    request.app.state.session_http_admission.activities.consume("session_activity_rate")
    session = await request.app.state.anonymous_sessions.renew_for_activity(credential)
    if session is None:
        raise error(401, "session_invalid", "No active anonymous session.")
    return active_response(request, session, credential)


@router.delete("", status_code=204)
async def revoke_session(request: Request):
    credential = required_credential(request)
    require_csrf(request, get_settings(), credential)
    session = await request.app.state.anonymous_sessions.revoke(credential)
    if session is None:
        raise error(401, "session_invalid", "No active anonymous session.")
    response = Response(status_code=204)
    clear_cookie(response)
    return response
