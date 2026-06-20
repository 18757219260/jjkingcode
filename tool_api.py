# tool_api.py
import time, threading
from typing import Dict, Optional
from dialogue import DialogueManager
from extractor import LLMExtractor
from db import Database


class FarmingRecordTool:
    def __init__(self, api_key: str, model="deepseek-chat",
                 base_url: Optional[str] = None, db_path="data", ttl=8600):
        self.extractor = LLMExtractor(api_key=api_key, model=model, base_url=base_url)
        self.db = Database(db_path); self.db.init()
        self._sessions: Dict[str, DialogueManager] = {}
        self._session_times: Dict[str, float] = {}
        self._locks: Dict[str, threading.Lock] = {}
        self._ttl = ttl; self._global_lock = threading.Lock()

    def _get_session_lock(self, sid: str) -> threading.Lock:
        with self._global_lock:
            if sid not in self._locks:
                self._locks[sid] = threading.Lock()
            return self._locks[sid]

    def _evict_expired(self):
        now = time.time()
        with self._global_lock:
            expired = [s for s, t in self._session_times.items() if now - t > self._ttl]
            for s in expired:
                self._sessions.pop(s, None)
                self._session_times.pop(s, None)
                self._locks.pop(s, None)

    def run(self, ui: str, sid: str, fid: str) -> dict:
        self._evict_expired()
        with self._global_lock:
            if sid not in self._sessions:
                self._sessions[sid] = DialogueManager(sid, fid, self.extractor, self.db)
            self._session_times[sid] = time.time()
            mgr = self._sessions[sid]
        lock = self._get_session_lock(sid)
        with lock: return mgr.process(ui)

    def reset_session(self, sid: str):
        with self._global_lock:
            self._sessions.pop(sid, None)
            self._session_times.pop(sid, None)
            self._locks.pop(sid, None)
