"""Tests for defect fixes and architectural improvements (Part 8: Memory Subsystem).

Covers:
1. Chinese slugification in _slugify (preventing empty '.md' collisions).
2. MemorySearch scope parameter propagation to search_memory.
3. Resilient JSON extraction handling ```json markdown fences in consolidator and context.
4. Handling of role='tool' in consolidate_session (not attributed to Assistant).
5. Frontmatter formatting deduplication in store.py.
6. MemoryEntry -> dict conversion deduplication in context.py.
7. Multi-user isolation (user_id / openid) preventing cross-tenant memory leakage.
8. Support for 'reflexion' memory type in taxonomy and tool schema.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from jjkingcode.memory.store import (
    MemoryEntry,
    _slugify,
    save_memory,
    delete_memory,
    get_memory_dir,
    load_entries,
    load_index,
    search_memory,
    format_frontmatter,
    touch_last_used,
    mark_verified,
    USER_MEMORY_DIR,
)
from jjkingcode.memory.context import (
    find_relevant_memories,
    get_memory_context,
    entry_to_dict,
)
from jjkingcode.memory.consolidator import consolidate_session, _extract_json
from jjkingcode.memory.tools import (
    _memory_save,
    _memory_search,
    _memory_delete,
    _memory_list,
    _memory_verify,
)
from jjkingcode.memory.types import MEMORY_TYPES


# ── Bug 1: _slugify with Chinese characters ──────────────────────────────────

def test_slugify_preserves_chinese_characters():
    """_slugify must keep Chinese characters and not return empty string."""
    s1 = _slugify("东田水稻品种偏好")
    assert s1 == "东田水稻品种偏好"
    assert s1 != ""
    assert not s1.startswith(".")

    s2 = _slugify("农户施肥习惯_2026")
    assert "农户施肥习惯" in s2

    # Punctuation only fallback
    s3 = _slugify("???!!!")
    assert s3.startswith("mem_")
    assert len(s3) > 4


def test_chinese_memory_save_and_delete(tmp_path, monkeypatch):
    """Saving and deleting memories with Chinese names must not create or overwrite '.md'."""
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("jjkingcode.memory.store.get_memory_dir", lambda *args, **kwargs: mem_dir)

    e1 = MemoryEntry(
        name="东田水稻品种偏好",
        description="东田主种南粳46",
        type="user",
        content="偏好南粳46，抗倒伏较好",
    )
    e2 = MemoryEntry(
        name="农户施肥习惯",
        description="分蘖期追肥习惯",
        type="feedback",
        content="梅雨季注意防暴雨淋溶",
    )

    save_memory(e1, scope="user")
    assert (mem_dir / "东田水稻品种偏好.md").exists()
    assert not (mem_dir / ".md").exists()

    save_memory(e2, scope="user")
    assert (mem_dir / "农户施肥习惯.md").exists()
    assert (mem_dir / "东田水稻品种偏好.md").exists()

    delete_memory("农户施肥习惯", scope="user")
    assert not (mem_dir / "农户施肥习惯.md").exists()
    assert (mem_dir / "东田水稻品种偏好.md").exists()


# ── Bug 2: MemorySearch scope parameter propagation ─────────────────────────

def test_memory_search_scope_filtering(tmp_path, monkeypatch):
    """MemorySearch must respect the 'scope' parameter ('user', 'project', 'all')."""
    user_dir = tmp_path / "user_mem"
    proj_dir = tmp_path / "proj_mem"
    user_dir.mkdir(parents=True)
    proj_dir.mkdir(parents=True)

    def mock_get_mem_dir(scope="user", *args, **kwargs):
        return proj_dir if scope == "project" else user_dir

    monkeypatch.setattr("jjkingcode.memory.store.get_memory_dir", mock_get_mem_dir)
    monkeypatch.setattr("jjkingcode.memory.context.get_memory_dir", mock_get_mem_dir)

    e_user = MemoryEntry(name="user_note", description="user scope item", type="user", content="fertilizer")
    e_proj = MemoryEntry(name="proj_note", description="project scope item", type="project", content="fertilizer")

    save_memory(e_user, scope="user")
    save_memory(e_proj, scope="project")

    # Search user scope only
    res_user = _memory_search({"query": "fertilizer", "scope": "user"}, {})
    assert "user_note" in res_user
    assert "proj_note" not in res_user

    # Search project scope only
    res_proj = _memory_search({"query": "fertilizer", "scope": "project"}, {})
    assert "proj_note" in res_proj
    assert "user_note" not in res_proj

    # Search all
    res_all = _memory_search({"query": "fertilizer", "scope": "all"}, {})
    assert "user_note" in res_all
    assert "proj_note" in res_all


# ── Bug 3: Resilient JSON parsing in consolidator and context ────────────────

def test_extract_json_with_fences_and_noise():
    """_extract_json must extract valid json despite ```json fences and surrounding chatter."""
    raw1 = "```json\n{\"memories\": [{\"name\": \"test_mem\", \"type\": \"user\", \"description\": \"desc\", \"content\": \"c\"}]}\n```"
    parsed1 = _extract_json(raw1)
    assert parsed1 is not None
    assert "memories" in parsed1
    assert parsed1["memories"][0]["name"] == "test_mem"

    raw2 = "Sure, here is the result:\n```\n{\"indices\": [0, 2]}\n```\nHope that helps!"
    parsed2 = _extract_json(raw2)
    assert parsed2 == {"indices": [0, 2]}


def test_consolidate_session_with_fenced_json(tmp_path, monkeypatch):
    """consolidate_session must succeed even when model output is enclosed in ```json."""
    mem_dir = tmp_path / "memory"
    mem_dir.mkdir(parents=True)
    monkeypatch.setattr("jjkingcode.memory.store.get_memory_dir", lambda *args, **kwargs: mem_dir)

    messages = [
        {"role": "user", "content": f"Message {i}"} for i in range(10)
    ]

    mock_event = MagicMock()
    mock_event.text = (
        "```json\n"
        "{\n"
        '  "memories": [\n'
        '    {"name": "rice_yield_target", "type": "project", "description": "target yield", "content": "aim for 650kg/mu"}\n'
        "  ]\n"
        "}\n"
        "```"
    )

    from jjkingcode.core.providers import AssistantTurn
    mock_event.__class__ = AssistantTurn

    with patch("jjkingcode.core.providers.stream", return_value=[mock_event]):
        saved = consolidate_session(messages, {"model": "test-model"})
        assert saved == ["rice_yield_target"]
        assert (mem_dir / "rice_yield_target.md").exists()


# ── Bug 4: consolidate_session skips role='tool' ─────────────────────────────

def test_consolidate_session_skips_tool_role():
    """consolidate_session must not label role='tool' output as Assistant:."""
    messages = [
        {"role": "user", "content": "Run soil test"},
        {"role": "assistant", "content": "Running test now"},
        {"role": "tool", "content": "TOOL RAW LOG: pH 6.5, Nitrogen 120mg/kg"},
        {"role": "user", "content": "Great, what next?"},
        {"role": "assistant", "content": "We should apply topdressing"},
        {"role": "user", "content": "Okay noted"},
        {"role": "assistant", "content": "Confirmed"},
        {"role": "user", "content": "Keep going"},
    ]

    captured_prompt = []

    def mock_stream(**kwargs):
        captured_prompt.append(kwargs["messages"][0]["content"])
        from jjkingcode.core.providers import AssistantTurn
        ev = MagicMock(spec=AssistantTurn)
        ev.text = '{"memories": []}'
        return [ev]

    with patch("jjkingcode.core.providers.stream", side_effect=mock_stream):
        consolidate_session(messages, {"model": "test-model"})

    assert len(captured_prompt) == 1
    transcript = captured_prompt[0]
    # Tool output must not be labelled Assistant:
    assert "Assistant: TOOL RAW LOG" not in transcript
    assert "TOOL RAW LOG" not in transcript


# ── Redundancy 1: Frontmatter Deduplication ──────────────────────────────────

def test_format_frontmatter_helper():
    """format_frontmatter must produce standard YAML frontmatter consistently."""
    meta = {
        "name": "crop_nitrogen",
        "description": "nitrogen limit",
        "type": "feedback",
        "created": "2026-05-01",
        "last_verified": "2026-05-01",
        "confidence": 0.85,
    }
    rendered = format_frontmatter(meta, "Do not exceed 15kg/mu.")
    assert rendered.startswith("---\n")
    assert "name: crop_nitrogen\n" in rendered
    assert "confidence: 0.85\n" in rendered
    assert "Do not exceed 15kg/mu." in rendered


# ── Redundancy 2: MemoryEntry -> dict Deduplication ──────────────────────────

def test_entry_to_dict_helper():
    """entry_to_dict must assemble all 12 standard memory attributes."""
    entry = MemoryEntry(
        name="test_wheat",
        description="wheat preference",
        type="user",
        content="likes Yangmai 23",
        file_path="/tmp/test_wheat.md",
        created="2026-04-01",
        last_verified="2026-04-02",
        confidence=0.9,
        source="user",
    )
    d = entry_to_dict(entry, {entry.file_path: 1000.0})
    assert d["name"] == "test_wheat"
    assert d["description"] == "wheat preference"
    assert d["type"] == "user"
    assert d["content"] == "likes Yangmai 23"
    assert d["mtime_s"] == 1000.0
    assert d["confidence"] == 0.9
    assert d["last_verified"] == "2026-04-02"


# ── Unreasonable Design 1: Multi-User Isolation ─────────────────────────────

def test_multi_user_memory_isolation(tmp_path, monkeypatch):
    """Different user_ids must write to separate user memory directories and not contaminate each other."""
    base_dir = tmp_path / "global_jjkingcode"
    monkeypatch.setattr("jjkingcode.memory.store.USER_MEMORY_DIR", base_dir)

    user1_cfg = {"_authenticated_user_id": 101}
    user2_cfg = {"_authenticated_user_id": 202}

    # User 1 saves a preference
    _memory_save({
        "name": "农田位置与品种",
        "type": "user",
        "description": "东村南粳46",
        "content": "田在东村5组，种南粳46",
    }, user1_cfg)

    # User 2 saves a completely different preference
    _memory_save({
        "name": "农田位置与品种",
        "type": "user",
        "description": "西村镇稻99",
        "content": "田在西村2组，种镇稻99",
    }, user2_cfg)

    # User 1's search should see East village, NOT West village
    u1_search = _memory_search({"query": "农田"}, user1_cfg)
    assert "东村南粳46" in u1_search
    assert "西村镇稻99" not in u1_search

    # User 2's search should see West village, NOT East village
    u2_search = _memory_search({"query": "农田"}, user2_cfg)
    assert "西村镇稻99" in u2_search
    assert "东村南粳46" not in u2_search

    # Context injection for user 1 must not contain user 2's data
    u1_ctx = get_memory_context(config=user1_cfg)
    assert "东村南粳46" in u1_ctx
    assert "西村镇稻99" not in u1_ctx


# ── Unreasonable Design 2: Reflexion Memory Type Support ─────────────────────

def test_reflexion_memory_type_supported():
    """Taxonomy and MemorySave must permit 'reflexion' for cross-season multi-turn experiments."""
    assert "reflexion" in MEMORY_TYPES

    save_res = _memory_save({
        "name": "2023水稻梅雨期倒伏反思",
        "type": "reflexion",
        "description": "梅雨季追肥过量反思",
        "content": "2023年梅雨期分蘖肥过量施氮20kg导致拔节期徒长倒伏。**How to apply:** 梅雨期分蘖肥削减30%。",
    }, {})
    assert "reflexion" in save_res


# ── Flexibility Enhancements ────────────────────────────────────────────────

def test_slugify_preserves_hyphens():
    """_slugify must preserve hyphens for dated and multi-part filenames."""
    s = _slugify("2024-05-15-水稻基肥-方案A")
    assert s == "2024-05-15-水稻基肥-方案a"
    assert "-" in s


def test_format_frontmatter_preserves_custom_metadata():
    """format_frontmatter must preserve domain-specific metadata without dropping keys."""
    meta = {
        "name": "dongtian_2025",
        "description": "rice trial",
        "type": "reflexion",
        "crop": "rice",
        "season": "2025",
        "plot_id": "dongtian_03",
    }
    rendered = format_frontmatter(meta, "Trial note body")
    assert "crop: rice" in rendered
    assert "season: 2025" in rendered
    assert "plot_id: dongtian_03" in rendered
    assert "name: dongtian_2025" in rendered


def test_flexible_multi_keyword_search(tmp_path, monkeypatch):
    """search_memory must match non-contiguous space-separated terms."""
    mem_dir = tmp_path / "mem"
    mem_dir.mkdir(parents=True)
    monkeypatch.setattr("jjkingcode.memory.store.get_memory_dir", lambda *args, **kwargs: mem_dir)

    e1 = MemoryEntry(
        name="南粳46全生育期纪要",
        description="东田试种经验",
        type="reflexion",
        content="拔节孕穗期梅雨暴雨，追施复合肥防倒伏",
    )
    e2 = MemoryEntry(
        name="西村镇稻99常规管理",
        description="常规施肥",
        type="user",
        content="基肥施用碳铵",
    )
    save_memory(e1, scope="user")
    save_memory(e2, scope="user")

    # Non-contiguous query: "南粳46 暴雨"
    res1 = search_memory("南粳46 暴雨", scope="user")
    assert len(res1) == 1
    assert res1[0].name == "南粳46全生育期纪要"

    # Multi-term query: "东田 拔节"
    res2 = search_memory("东田 拔节", scope="user")
    assert len(res2) == 1
    assert res2[0].name == "南粳46全生育期纪要"


def test_open_domain_memory_types_in_tool():
    """MemorySave must allow open domain-specific types without schema rejection."""
    save_res = _memory_save({
        "name": "水稻物候日历",
        "type": "crop_calendar",
        "description": "关键生育期节点",
        "content": "5月播种，6月分蘖，8月拔节孕穗，9月抽穗扬花",
    }, {})
    assert "crop_calendar" in save_res


def test_configurable_memory_dir(tmp_path, monkeypatch):
    """Memory directory must be configurable via JJKINGCODE_MEMORY_DIR or config['memory_dir']."""
    custom_dir = tmp_path / "custom_env_mem"
    monkeypatch.setenv("JJKINGCODE_MEMORY_DIR", str(custom_dir))

    mem_dir = get_memory_dir("user")
    assert mem_dir == custom_dir

    # Explicit config parameter override
    config_dir = tmp_path / "custom_cfg_mem"
    cfg_mem_dir = get_memory_dir("user", config={"memory_dir": str(config_dir)})
    assert cfg_mem_dir == config_dir
