"""Local bootstrap and identity endpoints (no login required)."""
from __future__ import annotations

from fastapi import APIRouter

from jjkingcode.web import db
from jjkingcode.web.security import LOCAL_OWNER_ID

router = APIRouter(tags=["auth"])


def _bootstrap_payload() -> dict:
    project = db.repo.ensure_default_project()
    return {
        "ok": True,
        "has_users": True,
        "no_auth": True,
        "default_project_id": project["id"],
        "default_project_path": project["root_path"],
    }


@router.get("/api/auth/bootstrap")
def get_auth_bootstrap():
    return _bootstrap_payload()


@router.get("/api/auth/whoami")
def get_whoami():
    return {"user": {"id": LOCAL_OWNER_ID, "username": "local", "is_admin": True}}
