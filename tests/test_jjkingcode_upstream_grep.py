from __future__ import annotations

import shutil

import pytest

from jjkingcode.tools.registry import clear_tool_cache
from jjkingcode.tools import execute_tool


@pytest.fixture(params=["grep", "rg"])
def corpus(request, tmp_path, monkeypatch):
    backend = request.param
    executable = shutil.which(backend)
    if executable is None:
        pytest.skip(f"{backend} is unavailable")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    (binaries / backend).symlink_to(executable)
    monkeypatch.setenv("PATH", str(binaries))
    root = tmp_path / "corpus"
    (root / "sub").mkdir(parents=True)
    (root / "a.md").write_text("alpha\nProject Falcon launch\n", encoding="utf-8")
    (root / "sub" / "b.py").write_text("falcon = 1\nfalcon += 1\n", encoding="utf-8")
    (root / "c.txt").write_text("nothing here\n", encoding="utf-8")
    yield root
    clear_tool_cache()


def search(root, pattern, **options):
    return execute_tool("Grep", {"pattern": pattern, "path": str(root), **options},
                        config={"model": "openai/gpt-4o-mini", "_session_id": str(root)})


def test_grep_fallback_finds_matching_files_recursively(corpus):
    result = search(corpus, "Falcon", case_insensitive=True)
    assert "a.md" in result and "b.py" in result and "c.txt" not in result


def test_grep_content_includes_line_numbers(corpus):
    result = search(corpus, "Falcon", output_mode="content")
    assert "a.md:2:Project Falcon launch" in result


def test_grep_count_omits_zero_match_files(corpus):
    result = search(corpus, "falcon", output_mode="count")
    assert result.strip().endswith("b.py:2")
    assert "a.md" not in result and "c.txt" not in result


def test_grep_respects_file_glob(corpus):
    result = search(corpus, "falcon", glob="*.py", case_insensitive=True)
    assert "b.py" in result and "a.md" not in result


def test_grep_supports_alternation(corpus):
    result = search(corpus, "alpha|nothing")
    assert "a.md" in result and "c.txt" in result


def test_grep_pattern_can_start_with_dash(corpus):
    (corpus / "d.txt").write_text("--flag value\n", encoding="utf-8")
    assert "d.txt" in search(corpus, "--flag")


def test_grep_no_match_is_not_an_execution_error(corpus):
    assert search(corpus, "not-present-anywhere") == "No matches found"


def test_grep_missing_path_reports_execution_error(corpus):
    assert search(corpus / "does-not-exist", "x").startswith("Error:")


def test_grep_invalid_regex_reports_execution_error(corpus):
    assert search(corpus, "[").startswith("Error:")
