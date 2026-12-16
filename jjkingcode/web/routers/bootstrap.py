"""Local workspace bootstrap endpoint (no login required)."""
from __future__ import annotations

from fastapi import APIRouter

from jjkingcode.web import db

router = APIRouter(tags=["bootstrap"])


def _bootstrap_payload() -> dict:
    project = db.repo.ensure_default_project()
    return {
        "ok": True,
        "default_project_id": project["id"],
        "default_project_path": project["root_path"],
    }


@router.get("/api/bootstrap")
def get_bootstrap():
    return _bootstrap_payload()
