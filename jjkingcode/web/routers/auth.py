"""Cookie authentication using the existing password hashes and JWT secret."""
from __future__ import annotations

import secrets
import threading

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field

from jjkingcode.web import db
from jjkingcode.web.auth import (
    COOKIE_NAME, JWT_TTL_SECONDS, hash_password, issue_token, verify_password,
)
from jjkingcode.web.protocol import PublicModel
from jjkingcode.web.security import get_current_user_id

router = APIRouter(prefix="/api/auth", tags=["auth"])
_registration_lock = threading.Lock()


class Credentials(PublicModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=4096)


def authenticated_response(request: Request, response: Response, user: dict):
    secure = request.url.scheme == "https"
    response.set_cookie(COOKIE_NAME, issue_token(user["id"], user["username"]),
        max_age=JWT_TTL_SECONDS, httponly=True, secure=secure, samesite="strict", path="/")
    response.set_cookie("ccsrf", secrets.token_urlsafe(24), max_age=86400,
                        secure=secure, httponly=False, samesite="strict", path="/")
    return {"ok": True, "user": {key: user[key] for key in ("id", "username", "is_admin")}}


@router.get("/bootstrap")
def get_bootstrap(request: Request):
    return {"has_users": db.repo.user_count() > 0,
            "no_auth": bool(getattr(request.app.state, "no_auth", False))}


@router.post("/register")
def post_register(body: Credentials, request: Request, response: Response):
    username = body.username.strip()
    if len(username) < 2 or len(body.password) < 6:
        raise HTTPException(400, "username >= 2 chars, password >= 6")
    password_hash = hash_password(body.password)
    # The production runtime is one process; serialize the first-admin decision.
    with _registration_lock:
        if db.repo.get_user_by_username(username) is not None:
            raise HTTPException(409, "username taken")
        user = db.repo.create_user(username, password_hash, is_admin=db.repo.user_count() == 0)
    from jjkingcode.web.logging_setup import incr
    incr("auth_registrations_total")
    return authenticated_response(request, response, user)


@router.post("/login")
def post_login(body: Credentials, request: Request, response: Response):
    from jjkingcode.web.logging_setup import incr
    user = db.repo.get_user_by_username(body.username.strip())
    if not user or not verify_password(body.password, user["password_hash"]):
        incr("auth_logins_failed")
        raise HTTPException(401, "invalid credentials")
    incr("auth_logins_total")
    return authenticated_response(request, response, user)


@router.post("/logout")
def post_logout(request: Request, response: Response):
    uid = get_current_user_id(request)
    if uid is not None:
        request.app.state.gis.clear(uid=uid)
        from jjkingcode.core.gateway_models import invalidate_owner
        invalidate_owner(uid)
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="strict")
    response.delete_cookie("ccsrf", path="/", samesite="strict")
    return {"ok": True}


@router.get("/whoami")
def get_whoami(request: Request):
    uid = get_current_user_id(request)
    user = db.repo.get_user(uid) if uid is not None else None
    if user is None:
        raise HTTPException(401, "not logged in")
    return {"user": user}
