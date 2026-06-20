# tests/test_db.py
import pytest, tempfile, shutil
from pathlib import Path
from db import Database


@pytest.fixture
def db():
    tmp = tempfile.mkdtemp()
    d = Database(data_dir=tmp); d.init(); yield d; shutil.rmtree(tmp)


def test_save_and_load_draft(db):
    db.save_draft("s1", {"a": 1})
    assert db.load_draft("s1") == {"a": 1}


def test_draft_updates(db):
    db.save_draft("s1", {"a": 1}); db.save_draft("s1", {"b": 2})
    assert db.load_draft("s1") == {"b": 2}


def test_save_completed_removes_draft(db):
    db.save_draft("s1", {"a": 1})
    db.save_completed("s1", {"x": "y"})
    assert db.load_completed("s1") == {"x": "y"}
    assert db.load_draft("s1") is None


def test_nonexistent(db):
    assert db.load_draft("nope") is None
    assert db.load_completed("nope") is None
