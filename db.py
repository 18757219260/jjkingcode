# db.py
import json
from pathlib import Path
from typing import Optional


class Database:
    def __init__(self, data_dir="data"):
        self.data_dir = Path(data_dir)
        self.draft_dir = self.data_dir / "drafts"
        self.completed_dir = self.data_dir / "completed"

    def init(self):
        self.draft_dir.mkdir(parents=True, exist_ok=True)
        self.completed_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, sid: str, status: str) -> Path:
        d = self.draft_dir if status == "draft" else self.completed_dir
        return d / f"{sid}.json"

    def _atomic_write(self, p: Path, data: dict):
        temp_p = p.with_suffix(".tmp")
        try:
            temp_p.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            temp_p.replace(p)
        finally:
            if temp_p.exists():
                temp_p.unlink()

    def save_draft(self, sid: str, data: dict):
        self._atomic_write(self._path(sid, "draft"), data)

    def load_draft(self, sid: str) -> Optional[dict]:
        p = self._path(sid, "draft")
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def save_completed(self, sid: str, data: dict):
        self._atomic_write(self._path(sid, "completed"), data)
        draft_p = self._path(sid, "draft")
        if draft_p.exists():
            try: draft_p.unlink()
            except OSError: pass

    def load_completed(self, sid: str) -> Optional[dict]:
        p = self._path(sid, "completed")
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
