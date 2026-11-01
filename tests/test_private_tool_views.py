"""Public tool cards must not replay managed private-input reads."""
from pathlib import Path

from jjkingcode.web.tool_views import PRIVATE_READ_RESULT, public_tool_calls, public_tool_inputs


def test_private_input_projection_does_not_modify_native_arguments_or_result(tmp_path):
    private = tmp_path / "sessions" / "1" / "s" / "skill_inputs" / "aoi.geojson"
    args = {"file_path": str(private)}
    config = {"_worktree_cwd": str(tmp_path / "run"), "_input_files": [{"path": str(private)}]}
    view = public_tool_inputs("Read", args, config)
    assert view == {"file_path": "aoi.geojson", "source": "private_input"}
    assert args == {"file_path": str(private)}
    original = [{"name": "Read", "inputs": args, "result": "PRIVATE_COORDINATES", "status": "done"}]
    projected = public_tool_calls(original)
    assert projected[0]["result"] == PRIVATE_READ_RESULT
    assert projected[0]["inputs"]["file_path"] == "aoi.geojson"
    assert original[0]["result"] == "PRIVATE_COORDINATES"


def test_normal_working_file_read_remains_visible(tmp_path):
    args = {"file_path": "script.py"}
    config = {"_worktree_cwd": str(tmp_path), "_input_files": []}
    assert public_tool_inputs("Read", args, config) == args
    calls = [{"name": "Read", "inputs": args, "result": "print('fixture')", "status": "done"}]
    assert public_tool_calls(calls) == calls


def test_alias_and_search_scope_of_private_input_are_redacted(tmp_path):
    private = tmp_path / "skill_inputs" / "packet.json"
    private.parent.mkdir()
    private.write_text("private fixture")
    work = tmp_path / "work"
    work.mkdir()
    (work / "alias.json").symlink_to(private)
    config = {"_worktree_cwd": str(work), "_input_files": [{"path": str(private)}], "_readonly_roots": [str(private.parent)]}
    assert public_tool_inputs("Read", {"file_path": "alias.json"}, config)["source"] == "private_input"
    search = public_tool_inputs("Grep", {"path": str(tmp_path), "pattern": "sensitive query"}, config)
    assert search["source"] == "private_input" and "pattern" not in search


def test_old_attachment_inputs_and_denials_are_projected_without_rewriting_rows():
    calls = [{"name": "Read", "inputs": {"file_path": "inputs/owned-note.txt"}, "result": "private text", "status": "denied"}]
    assert public_tool_calls(calls)[0]["result"] == "私有输入工具操作已拒绝。"
    assert calls[0]["result"] == "private text"
