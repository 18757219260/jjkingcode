"""tools_notebook.py — NotebookEdit tool implementation."""
from __future__ import annotations

import json
from pathlib import Path
import random
import re
import string

import jjkingcode.tools.file_state as file_state
from jjkingcode.tools.registry import ToolOutcome
from jjkingcode.tools.security import _check_path_allowed

_MAX_NOTEBOOK_BYTES = 16 * 1024 * 1024


class _NotebookError(Exception):
    def __init__(self, message: str, code: str = "invalid_argument"):
        super().__init__(message)
        self.message = message
        self.code = code


def _parse_cell_id(cell_id: str) -> int | None:
    """Convert 'cell-N' shorthand to integer index; return None otherwise."""
    m = re.fullmatch(r"cell-(\d+)", cell_id)
    return int(m.group(1)) if m else None


def _notebook_edit_outcome(
    notebook_path: str,
    new_source: str = "",
    cell_id: str | None = None,
    cell_type: str | None = None,
    edit_mode: str = "replace",
    config: dict | None = None,
) -> ToolOutcome:
    if isinstance(config, dict):
        denied = _check_path_allowed(notebook_path, config, read_only=False)
        if denied:
            return ToolOutcome(denied, "denied", "path_denied")

    p = Path(notebook_path)
    if p.suffix != ".ipynb":
        return ToolOutcome("Error: file must be a Jupyter notebook (.ipynb)", "error", "invalid_argument")
    if edit_mode not in ("replace", "insert", "delete"):
        return ToolOutcome(
            f"Error: unknown edit_mode '{edit_mode}' — use replace, insert, or delete",
            "error",
            "invalid_argument",
        )
    if edit_mode == "insert" and not cell_type:
        return ToolOutcome(
            "Error: cell_type is required for insert ('code' or 'markdown')",
            "error",
            "invalid_argument",
        )
    if edit_mode in ("replace", "delete") and not cell_id:
        return ToolOutcome(f"Error: cell_id is required for {edit_mode}", "error", "invalid_argument")

    applied_id = [cell_id]

    def _transform(previous: str | None) -> str:
        try:
            nb = json.loads(previous or "")
        except json.JSONDecodeError as e:
            raise _NotebookError(f"Error: notebook is not valid JSON: {e}", "invalid_notebook") from e
        if not isinstance(nb, dict) or not isinstance(nb.get("cells", []), list):
            raise _NotebookError("Error: notebook JSON must contain a 'cells' list", "invalid_notebook")

        cells = list(nb.get("cells", []))

        def _resolve_index(cid: str) -> int | None:
            for i, c in enumerate(cells):
                if isinstance(c, dict) and c.get("id") == cid:
                    return i
            idx = _parse_cell_id(cid)
            if idx is not None and 0 <= idx < len(cells):
                return idx
            return None

        target_id = cell_id
        if edit_mode == "replace":
            idx = _resolve_index(cell_id or "")
            if idx is None:
                raise _NotebookError(f"Error: cell '{cell_id}' not found", "cell_not_found")
            target = dict(cells[idx])
            target["source"] = new_source
            if cell_type and cell_type != target.get("cell_type"):
                target["cell_type"] = cell_type
            if target.get("cell_type") == "code":
                target["execution_count"] = None
                target["outputs"] = []
            cells[idx] = target
        elif edit_mode == "insert":
            nbformat = nb.get("nbformat", 4)
            nbformat_minor = nb.get("nbformat_minor", 0)
            use_ids = nbformat > 4 or (nbformat == 4 and nbformat_minor >= 5)
            new_id = None
            if use_ids:
                new_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
            if cell_type == "markdown":
                new_cell = {"cell_type": "markdown", "source": new_source, "metadata": {}}
            else:
                new_cell = {
                    "cell_type": "code",
                    "source": new_source,
                    "metadata": {},
                    "execution_count": None,
                    "outputs": [],
                }
            if use_ids and new_id:
                new_cell["id"] = new_id
            if cell_id:
                idx = _resolve_index(cell_id)
                if idx is None:
                    raise _NotebookError(f"Error: cell '{cell_id}' not found", "cell_not_found")
                cells.insert(idx + 1, new_cell)
            else:
                cells.insert(0, new_cell)
            target_id = new_id or cell_id
        else:  # delete
            idx = _resolve_index(cell_id or "")
            if idx is None:
                raise _NotebookError(f"Error: cell '{cell_id}' not found", "cell_not_found")
            cells.pop(idx)

        applied_id[0] = target_id
        nb["cells"] = cells
        return json.dumps(nb, indent=1, ensure_ascii=False)

    effective_cfg = config if isinstance(config, dict) else {}
    try:
        file_state.mutate_text(
            notebook_path,
            effective_cfg,
            _transform,
            create=False,
            require_read=False,
            max_bytes=_MAX_NOTEBOOK_BYTES,
        )
    except _NotebookError as e:
        return ToolOutcome(e.message, "error", e.code)
    except file_state.FileEditError as e:
        if e.code == "file_not_found":
            return ToolOutcome(f"Error: notebook not found: {notebook_path}", "error", e.code)
        if e.code == "file_too_large_to_edit":
            return ToolOutcome("Error: notebook exceeds 16 MB size limit", "error", e.code)
        return ToolOutcome(f"Error: {e}", "error", e.code)
    except (OSError, UnicodeError, TypeError) as e:
        return ToolOutcome(f"Error: {type(e).__name__} editing {p.name}", "error", "filesystem_error")

    if edit_mode == "delete":
        return ToolOutcome(f"Deleted cell '{applied_id[0]}' from {notebook_path}")
    return ToolOutcome(f"NotebookEdit({edit_mode}) applied to cell '{applied_id[0]}' in {notebook_path}")


def _notebook_edit(
    notebook_path: str,
    new_source: str = "",
    cell_id: str | None = None,
    cell_type: str | None = None,
    edit_mode: str = "replace",
    config: dict | None = None,
) -> str:
    return str(_notebook_edit_outcome(
        notebook_path,
        new_source,
        cell_id=cell_id,
        cell_type=cell_type,
        edit_mode=edit_mode,
        config=config,
    ))
