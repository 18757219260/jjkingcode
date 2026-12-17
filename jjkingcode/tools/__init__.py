"""Tool definitions and implementations for JjKingCode.

Implementations live in focused sub-modules:
  tools.security     _check_path_allowed, _is_safe_bash
  tools.file         Read / Write / Edit / Glob + diff helpers
  tools.shell        Bash / Grep
  tools.web          WebFetch / WebSearch
  tools.notebook     NotebookEdit
  tools.diagnostics  GetDiagnostics
  tools.interaction  AskUserQuestion / SleepTimer / web input

This module re-exports every public symbol for backward compatibility,
holds the TOOL_SCHEMAS list, the execute_tool dispatcher, and calls
_register_builtins() which wires all built-ins into the tool registry.
"""
from __future__ import annotations

import importlib as _il
from pathlib import Path as _Path
from typing import Callable, Optional

# ── Re-exports (backward compat) ──────────────────────────────────────────

from jjkingcode.tools.security import (
    FILE_PATH_FIELDS, _check_path_allowed, _is_safe_bash, scoped_file_params,
)  # noqa: F401
from . import file  # noqa: F401

from jjkingcode.tools.file import (  # noqa: F401
    _read, _write, _edit, _glob, _summarize_large_file,
    generate_unified_diff, maybe_truncate_diff,
)

from jjkingcode.tools.shell import _bash, _grep, _kill_proc_tree, _has_rg  # noqa: F401

from jjkingcode.tools.web import _webfetch, _websearch  # noqa: F401

from jjkingcode.tools.notebook import _notebook_edit_outcome, _parse_cell_id  # noqa: F401

from jjkingcode.tools.diagnostics import (  # noqa: F401
    _get_diagnostics, _detect_language, _run_quietly,
)

from jjkingcode.tools.interaction import (  # noqa: F401
    _is_in_web_turn,
    _ask_user_question, question_tool,
    _sleeptimer,
)

from jjkingcode.tools.registry import ToolDef, ToolOutcome, register_tool
from jjkingcode.tools.raster import RASTER_OPTIONS_SCHEMA
from jjkingcode.tools.vector import VECTOR_OPTIONS_SCHEMA
from jjkingcode.voice.stt import PURE_AUDIO_EXTENSIONS as _PURE_AUDIO_EXTENSIONS
from jjkingcode.web.interaction_protocol import QuestionRequest
from jjkingcode.tools.registry import execute_tool_outcome as _registry_execute


# ── Tool JSON schemas (sent to the LLM API) ───────────────────────────────

_AUDIO_EXT_DESC = ", ".join(sorted(_PURE_AUDIO_EXTENSIONS))

TOOL_SCHEMAS = [
    {
        "name": "Read",
        "description": (
            "Unified polymorphic file reader. Directly reads source code and plain text "
            "(with 6-digit line numbers and offset/limit slicing), spreadsheets (.xlsx, .xls, .csv, .tsv), "
            "columnar tables (.parquet), documents (.pdf, .docx, .pptx), "
            "images with OCR and multimodal vision (.png, .jpg, .webp, .bmp, .gif), "
            f"audio recordings ({_AUDIO_EXT_DESC}) transcribed via the user's configured speech engine & hotwords "
            "(with native audio attached for verification when supported by the main model; always use Read directly "
            "for audio files rather than writing Bash/Python ASR scripts), "
            "agricultural remote sensing rasters (.tif, .tiff, .geotiff, .dem, .hgt, .asc), "
            "GIS vector datasets (.shp, .gpkg, .geojson, .kml, .gpx, .gdb), "
            "scientific multidimensional arrays (.nc, .h5, .hdf, .npy, .npz), "
            "and read-only ZIP archive listings (.zip)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Absolute file path"},
                "limit":     {"type": "integer", "description": "Max lines, transcript segments, records/rows, or archive entries to read"},
                "offset":    {"type": "integer", "description": "Start line or transcript segment (0-indexed, forces raw line-numbered slice on .csv/.tsv/.geojson/.kml/.gpx)"},
                "pages":     {"type": "string", "description": "Page/section/slide range for PDF, DOCX, or PPTX files (e.g. '1-5', '3', '1,3,5-8')"},
                "sheet":     {"type": "string", "description": "Sheet name or 1-based index for Excel files (.xlsx/.xls)"},
                "mode":      {"type": "string", "description": "Inspection mode: 'auto'/'data'/'summary'/'both' for spreadsheets, 'summary' for structured data (.json/.yaml/.yml/.xml/.sql), 'both'/'ocr'/'visual' for images, or 'raw' for raw text slice"},
                "language":  {"type": "string", "description": "OCR language for images (default: 'chi_sim+eng')"},
                "max_rows":  {"type": "integer", "description": "Alias of limit for spreadsheet/table preview rows"},
                "raster":    RASTER_OPTIONS_SCHEMA,
                "vector":    VECTOR_OPTIONS_SCHEMA,
                "force":     {"type": "boolean", "description": "If true, bypass binary guards and summary redirect to read raw text/slice directly."},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "SummarizeLargeFile",
        "description": (
            "Summarize a file that may be too large to fit in your context window. "
            "Reads the file (PDF / DOCX / PPTX / txt / md / code), splits it into adaptive chunks, "
            "summarizes each chunk in parallel via sub-LLM calls, and merges into one unified summary."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Absolute path to the file to summarize."},
                "focus": {"type": "string", "description": "Optional focus area for the summary."},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "Write",
        "description": "Write UTF-8 text. New files are created directly; overwriting requires a fresh Read of the current version in this session.",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "content":   {"type": "string"},
            },
            "required": ["file_path", "content"],
        },
    },
    {
        "name": "Edit",
        "description": (
            "Replace exact text in a UTF-8 file after a fresh Read. old_string must match exactly (including whitespace). "
            "If old_string appears multiple times, use replace_all=true or add more context."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path":   {"type": "string"},
                "old_string":  {"type": "string", "description": "Exact text to replace"},
                "new_string":  {"type": "string", "description": "Replacement text"},
                "replace_all": {"type": "boolean", "description": "Replace all occurrences"},
            },
            "required": ["file_path", "old_string", "new_string"],
        },
    },
    {
        "name": "Bash",
        "description": "Execute a shell command. Returns stdout+stderr. Stateless (no cd persistence).",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout": {"type": "integer", "description": "Seconds before timeout (default 30). Use 120-300 for package installs (npm, pip, npx), builds, and long-running commands."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "Glob",
        "description": "Find files matching a glob pattern. Returns sorted list of matching paths.",
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern e.g. **/*.py"},
                "path":    {"type": "string", "description": "Base directory (default: cwd)"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "Grep",
        "description": "Search file contents with regex using ripgrep (falls back to grep).",
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern":          {"type": "string", "description": "Regex pattern"},
                "path":             {"type": "string", "description": "File or directory to search"},
                "glob":             {"type": "string", "description": "File filter e.g. *.py"},
                "output_mode":      {
                    "type": "string",
                    "enum": ["content", "files_with_matches", "count"],
                    "description": "content=matching lines, files_with_matches=file paths, count=match counts",
                },
                "case_insensitive": {"type": "boolean"},
                "context":          {"type": "integer", "description": "Lines of context around matches"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "WebFetch",
        "description": "Fetch a URL and return its text content (HTML stripped).",
        "input_schema": {
            "type": "object",
            "properties": {
                "url":    {"type": "string"},
                "prompt": {"type": "string", "description": "Hint for what to extract"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "WebSearch",
        "description": "Search the web and return titles, links and snippets.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "NotebookEdit",
        "description": (
            "Edit a Jupyter notebook (.ipynb) cell. "
            "Supports replace (modify existing cell), insert (add new cell after cell_id), "
            "and delete (remove cell) operations. "
            "Read the notebook with the Read tool first to see cell IDs."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "notebook_path": {
                    "type": "string",
                    "description": "Absolute path to the .ipynb notebook file",
                },
                "new_source": {
                    "type": "string",
                    "description": "New source code/text for the cell",
                },
                "cell_id": {
                    "type": "string",
                    "description": (
                        "ID of the cell to edit. For insert, the new cell is inserted after this cell "
                        "(or at the beginning if omitted). Use 'cell-N' (0-indexed) if no IDs are set."
                    ),
                },
                "cell_type": {
                    "type": "string",
                    "enum": ["code", "markdown"],
                    "description": "Cell type. Required for insert; defaults to current type for replace.",
                },
                "edit_mode": {
                    "type": "string",
                    "enum": ["replace", "insert", "delete"],
                    "description": "replace (default) / insert / delete",
                },
            },
            "required": ["notebook_path"],
        },
    },
    {
        "name": "GetDiagnostics",
        "description": (
            "Get LSP-style diagnostics (errors, warnings, hints) for a source file. "
            "Uses pyright/mypy/flake8 for Python, tsc for TypeScript/JavaScript, "
            "and shellcheck for shell scripts. Returns structured diagnostic output."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Absolute or relative path to the file to diagnose",
                },
                "language": {
                    "type": "string",
                    "description": (
                        "Override auto-detected language: python, javascript, typescript, "
                        "shellscript. Omit to auto-detect from file extension."
                    ),
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "AskUserQuestion",
        "description": (
            "Request clarification, editable parameters, choices, or a decision when useful for the current task. "
            "Use verified facts for defaults and choose whether to ask based on user intent and available context. "
            "In an authenticated Web run, creates an owned interaction and ends this turn without blocking. "
            "Returns an interaction receipt; a validated user submission starts a linked follow-up turn. "
            "Always pass top-level `question` (never a `questions` array) and choose at most ONE of `options`, `form`, or `form_file`: "
            "for a single question pass `question` + `options` ([{label, description?}]) + optional `allow_freetext`; "
            "for multiple questions or typed inputs pass `question` + `form` ({version: 1, title, description?, submit_label?, fields: [...]}) "
            "where `allow_custom` is only for `select`/`radio` fields, and `multiselect` returns declared option values bounded by `min_selected`/`max_selected`. "
            "Large declarations may use `form_file`, a JSON file relative to this run's workspace. "
            "Tool execution follows the host's permission policy."
        ),
        "input_schema": QuestionRequest.model_json_schema(),
    },
    {
        "name": "SleepTimer",
        "description": (
            "Schedule a silent background timer. When the timer finishes, it injects an automated "
            "prompt: '(System Automated Event): The timer has finished...' so you can wake up and "
            "execute deferred monitoring tasks."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "seconds": {"type": "integer", "description": "Number of seconds to sleep before waking up."},
            },
            "required": ["seconds"],
        },
    },
]


def execute_tool_outcome(
    name: str,
    inputs: dict,
    permission_mode: str = "auto",
    ask_permission: Optional[Callable[[str], bool]] = None,
    config: dict = None,
) -> str:
    """Dispatch tool execution; ask permission for write/destructive ops."""
    cfg = config or {}

    # Reject disallowed paths before prompting; registry calls also check before cache lookup.
    inputs, denied = scoped_file_params(name, inputs, cfg)
    if denied:
        return ToolOutcome(denied, 'denied', 'path_denied')

    def _check(desc: str) -> bool:
        if permission_mode == "accept-all":
            return True
        if ask_permission:
            return ask_permission(desc)
        return False  # deny by default when no permission handler is set

    # NOTE: read fields with `.get(..., "")` rather than `inputs[...]`. When
    # a weak model fires a tool_call with empty/missing args (qwen2.5 + vLLM
    # is a known offender — see news.md "Be agentic on every model" entry),
    # the registered ToolDef's lambda already returns a friendly "missing
    # required parameter X" string that the model can self-correct from.
    # Raising KeyError here masks that path and surfaces a confusing
    # `Error executing Write: KeyError: 'file_path'` instead.
    if name == "Write":
        if not _check(f"Write to {inputs.get('file_path', '<missing path>')}"):
            return ToolOutcome("Denied: user rejected write operation", 'denied', 'permission_denied')
    elif name == "Edit":
        if not _check(f"Edit {inputs.get('file_path', '<missing path>')}"):
            return ToolOutcome("Denied: user rejected edit operation", 'denied', 'permission_denied')
    elif name == "Bash":
        cmd = inputs.get("command", "") or ""
        if permission_mode != "accept-all" and not _is_safe_bash(cmd, cfg):
            if not _check(f"Bash: {cmd or '<missing command>'}"):
                return ToolOutcome("Denied: user rejected bash command", 'denied', 'permission_denied')
    elif name == "NotebookEdit":
        if not _check(f"Edit notebook {inputs.get('notebook_path', '<missing path>')}"):
            return ToolOutcome("Denied: user rejected notebook edit operation", 'denied', 'permission_denied')

    return _registry_execute(name, inputs, cfg)


def execute_tool(name: str, inputs: dict, permission_mode: str = 'auto', ask_permission=None, config=None) -> str:
    return str(execute_tool_outcome(name, inputs, permission_mode, ask_permission, config))


# ── Built-in tool wrappers ───────────────────────────────────────────────

def _read_with_overflow_check(p: dict, c: dict = None) -> str:
    """Read wrapper that auto-redirects on too-large files. If the
    Read result would risk overflowing the model's context on the
    next API call, replace it with a short message routing the model
    to SummarizeLargeFile (for documents) or domain/spreadsheet tools (for data)."""
    cfg = c or {}
    if not p.get("file_path"):
        return "Error: missing required parameter 'file_path'"
    denied = _check_path_allowed(p["file_path"], cfg)
    if denied:
        return denied
    from jjkingcode.tools.file import read_requires_fresh_preview
    from jjkingcode.tools.file_state import canonical_path, remember_read

    tracks_text = read_requires_fresh_preview(p, cfg)
    result = _read(
        **p,
        max_bytes=cfg.get("tool_read_max_bytes", 256 * 1024),
        scan_max_bytes=cfg.get("tool_read_scan_max_bytes", 2 * 1024 * 1024),
        max_output_chars=cfg.get("tool_read_max_output_chars", 50_000),
        config=cfg,
        _capture_file_version=tracks_text,
    )
    if isinstance(result, ToolOutcome) and result.status != 'success':
        if tracks_text and result.error_code == 'file_not_found':
            remember_read(str(canonical_path(p['file_path'])), cfg, None)
        return result
    # A redirect is advice, not a view of the target bytes. Only record a
    # version when the native text preview is returned to the caller.
    observation = result.meta.pop('_file_observation', None) if isinstance(result, ToolOutcome) else None
    if not p.get('force') and p.get('mode') != 'raw' and not p.get('offset') and result and len(result) >= 8000:
        if _Path(p['file_path']).suffix.lower() not in (
            {
                '.xlsx', '.xls', '.tif', '.tiff', '.geotiff', '.dem', '.hgt', '.asc', '.shp', '.gpkg',
                '.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif', '.geojson',
            }
            | _PURE_AUDIO_EXTENSIONS
        ):
            from jjkingcode.tools.file import _maybe_redirect_to_summarize
            redirect = _maybe_redirect_to_summarize(result, p['file_path'], cfg)
            if redirect:
                return redirect
    if observation is not None:
        remember_read(str(canonical_path(p['file_path'])), cfg, observation)
    return result


def _is_auxiliary_agri_query_cmd(command: str) -> bool:
    """Check if command invokes the read-only reference tools (weather.py, geo_soil.py, variety.py)."""
    return any(tok in command for tok in ("tools/weather.py", "tools/geo_soil.py", "tools/variety.py"))


def _bash_with_config(p: dict, c: dict = None) -> str:
    cfg = c or {}
    command = p.get("command")
    if not isinstance(command, str) or not command.strip():
        return ToolOutcome("Error: Bash requires a non-empty 'command' argument (the shell command to run). Pass it like {\"command\": \"ls -la\"}.", 'error', 'invalid_command')
    settings = cfg.get("_bwrap_runner", {"mode": "trusted"})
    mode = settings.get("mode", "trusted")
    if mode == "invalid":
        return ToolOutcome("Error: execution mode configuration is invalid; no command was started.", 'error', 'invalid_execution_mode')

    is_aux_agri = _is_auxiliary_agri_query_cmd(command)
    allow_net = bool(cfg.get("allow_research_network", True if mode == "trusted" else False) or is_aux_agri)

    prepare_bash = cfg.get("_prepare_bash_checkpoint")
    process_factory = terminate_process = None
    if mode == "bwrap":
        if not settings.get("configured"):
            return ToolOutcome("Error: Bubblewrap mode is selected but bwrap/prlimit/user namespaces are not configured; no host fallback occurred.", 'error', 'execution_unavailable')
        runner = {}
        mem_cap = int(cfg.get("bwrap_address_space_bytes") or (4 * 1024 * 1024 * 1024 if cfg.get("research_task") else 1_073_741_824))
        def spawn(command, **options):
            from jjkingcode.tools.bwrap import BwrapRunner
            runner["instance"] = BwrapRunner(
                settings,
                cfg.get("_worktree_cwd"),
                cfg.get("_readonly_roots", []),
                allow_network=allow_net,
                address_space_bytes=mem_cap,
            )
            return runner["instance"].popen(command, **options)
        def terminate(proc):
            instance = runner.get("instance")
            return bool(instance and instance.terminate(proc))
        process_factory, terminate_process = spawn, terminate
    elif cfg.get("_command_surface") == "web" or cfg.get("_protect_agri_dir"):
        from jjkingcode.tools.bwrap import AgriDirShieldRunner, agri_shield_available
        from jjkingcode.tools.security import protected_agri_dir
        bwrap_bin = agri_shield_available()
        if not bwrap_bin:
            return ToolOutcome(
                "Error: agri production directory isolation (bwrap) is unavailable; refusing unshielded Bash execution.",
                'error',
                'execution_unavailable',
            )
        runner = {}
        agri_root = protected_agri_dir()
        def spawn(command, **options):
            runner["instance"] = AgriDirShieldRunner(bwrap_bin, agri_root, allow_network=allow_net)
            return runner["instance"].popen(command, **options)
        def terminate(proc):
            instance = runner.get("instance")
            return bool(instance and instance.terminate(proc))
        process_factory, terminate_process = spawn, terminate
    process_outcome = {}
    captured_call_id = None

    def exited(outcome):
        nonlocal captured_call_id
        process_outcome.update(outcome)
        callback = cfg.get("_on_process_exit")
        call_id = cfg.get("_tool_call_id", "")
        if callable(callback) and callback(call_id, outcome) is True:
            captured_call_id = call_id
    result = _bash(
        command, p.get("timeout", 30), cfg.get("_worktree_cwd"), cfg.get("shell_policy", "allow"),
        cfg.get("_session_id", "default"), cancel_check=cfg.get("_cancel_check"),
        on_unconfirmed_stop=cfg.get("_on_stop_unconfirmed"),
        on_output=(lambda stream, text: cfg["_on_process_output"](cfg.get("_tool_call_id", ""), stream, text))
            if callable(cfg.get("_on_process_output")) else None,
        on_exit=exited,
        redact_output=cfg.get("_redact_process_output"), process_factory=process_factory,
        terminate_process=terminate_process,
        **({'before_start': prepare_bash} if callable(prepare_bash) else {}),
    )
    if process_outcome:
        success = (process_outcome.get('exit_code') == 0
                   and process_outcome.get('termination_confirmed') is True
                   and process_outcome.get('reason') not in ('cancelled', 'timeout'))
        return ToolOutcome(result, 'success' if success else 'error', None if success else 'process_failed',
                           exit_code=process_outcome.get('exit_code'),
                           truncated=process_outcome.get('output_truncated') is True,
                           meta={**process_outcome, "retained_output_call_id": captured_call_id})
    # Only a trusted pre-launch Bash validation path has no process outcome.
    return ToolOutcome(result, 'error', 'process_not_started')


def _read_run_output(params: dict, config: dict) -> ToolOutcome:
    from jjkingcode.common.media import MediaError

    if set(params) - {"call_id", "cursor"}:
        return ToolOutcome("ReadRunOutput accepts only call_id and cursor.", 'error', 'invalid_parameters')
    resolve = config.get("_resolve_run_output")
    log = resolve(config) if callable(resolve) else None
    if log is None:
        return ToolOutcome("No active run output is bound to this tool.", 'error', 'tool_unavailable')
    try:
        return ToolOutcome(log.read_for_model(params["call_id"], params.get("cursor", 0)))
    except MediaError as exc:
        return ToolOutcome(exc.message, 'error', exc.code)


def _guarded_mutation(func, params: dict, config: dict):
    path = params.get('file_path')
    if not path:
        return ToolOutcome("Error: missing required parameter 'file_path'", 'error', 'missing_parameter')
    denied = _check_path_allowed(path, config, read_only=False)
    if denied:
        return ToolOutcome(denied, 'denied', 'path_denied')
    return func(**params, config=config)


# ── Register built-in tools with the plugin registry ─────────────────────

def _scoped_handler(name, handler):
    # ToolDef.func is also a public entry point independent of the dispatcher.
    def invoke(params, config):
        params, denied = scoped_file_params(name, params, config or {})
        if denied:
            return ToolOutcome(denied, 'denied', 'path_denied')
        return handler(params, config or {})
    return invoke


def _register_builtins() -> None:
    """Register all built-in tools into the central registry."""
    _schemas = {s["name"]: s for s in TOOL_SCHEMAS}

    _tool_defs = [
        ToolDef(
            name="Read",
            schema=_schemas["Read"],
            func=_read_with_overflow_check,
            read_only=True, concurrent_safe=True, cacheable=True,
        ),
        ToolDef(
            name="SummarizeLargeFile",
            schema=_schemas["SummarizeLargeFile"],
            func=_summarize_large_file,
            read_only=True, concurrent_safe=True, cacheable=True,
        ),
        ToolDef(
            name="Write",
            schema=_schemas["Write"],
            func=lambda p, c: _guarded_mutation(_write, p, c),
            read_only=False, concurrent_safe=False,
        ),
        ToolDef(
            name="Edit",
            schema=_schemas["Edit"],
            func=lambda p, c: _guarded_mutation(_edit, p, c),
            read_only=False, concurrent_safe=False,
        ),
        ToolDef(
            name="Bash",
            schema=_schemas["Bash"],
            func=_bash_with_config,
            read_only=False, concurrent_safe=False,
        ),
        ToolDef(
            name="ReadRunOutput",
            schema={"name": "ReadRunOutput", "description": "Read one bounded page of retained, redacted Bash output in the current task. Use the call_id from the Bash result and the returned next_cursor to continue when more is true. No rerun or file access.",
                    "input_schema": {"type": "object", "properties": {
                        "call_id": {"type": "string"}, "cursor": {"type": "integer", "minimum": 0}},
                        "required": ["call_id"], "additionalProperties": False}},
            func=_read_run_output, read_only=True, context_callback="_resolve_run_output",
        ),
        ToolDef(
            name="Glob",
            schema=_schemas["Glob"],
            func=lambda p, c: (
                "Error: Glob requires a non-empty 'pattern' argument "
                "(e.g. \"**/*.py\")."
                if not (isinstance(p.get("pattern"), str) and p["pattern"].strip())
                else _glob(p["pattern"], p.get("path"), c.get("_worktree_cwd"), config=c)
            ),
            read_only=True, concurrent_safe=True, cacheable=True,
        ),
        ToolDef(
            name="Grep",
            schema=_schemas["Grep"],
            func=lambda p, c: (
                "Error: Grep requires a non-empty 'pattern' argument "
                "(the regex to search for)."
                if not (isinstance(p.get("pattern"), str) and p["pattern"].strip())
                else _grep(
                    p["pattern"], p.get("path"), p.get("glob"),
                    p.get("output_mode", "files_with_matches"),
                    p.get("case_insensitive", False),
                    p.get("context", 0),
                    c.get("_worktree_cwd"),
                )
            ),
            read_only=True, concurrent_safe=True, cacheable=True,
        ),
        ToolDef(
            name="WebFetch",
            schema=_schemas["WebFetch"],
            func=lambda p, c: (
                _webfetch(
                    p["url"], p.get("prompt"),
                    max_bytes=c.get("web_fetch_max_bytes", 512 * 1024),
                    max_seconds=c.get("web_fetch_max_seconds", 30),
                )
                if isinstance(p.get("url"), str) and p["url"].strip()
                else "Error: WebFetch requires a non-empty 'url' "
                     "argument (the URL to fetch)."
            ),
            read_only=True, concurrent_safe=True, cacheable=True,
        ),
        ToolDef(
            name="WebSearch",
            schema=_schemas["WebSearch"],
            func=lambda p, c: (
                _websearch(
                    p["query"], config=c,
                    max_bytes=c.get("web_search_max_bytes", 512 * 1024),
                    max_seconds=c.get("web_search_max_seconds", 30),
                )
                if isinstance(p.get("query"), str) and p["query"].strip()
                else "Error: WebSearch requires a non-empty 'query' "
                     "argument (the search string). Pass it like "
                     "{\"query\": \"berkeley weather today\"}."
            ),
            read_only=True, concurrent_safe=True, cacheable=True,
        ),
        ToolDef(
            name="NotebookEdit",
            schema=_schemas["NotebookEdit"],
            func=lambda p, c: _notebook_edit_outcome(
                p["notebook_path"], p.get("new_source", ""),
                p.get("cell_id"), p.get("cell_type"),
                p.get("edit_mode", "replace"),
                config=c,
            ),
            read_only=False, concurrent_safe=False,
        ),
        ToolDef(
            name="GetDiagnostics",
            schema=_schemas["GetDiagnostics"],
            func=lambda p, c: _get_diagnostics(p["file_path"], p.get("language"), cwd=(c or {}).get("_worktree_cwd")),
            read_only=True, concurrent_safe=True, cacheable=True,
        ),
        ToolDef(
            name="AskUserQuestion",
            schema=_schemas["AskUserQuestion"],
            func=question_tool,
            read_only=True, concurrent_safe=False, may_request_input=True,
        ),
        ToolDef(
            name="SleepTimer",
            schema=_schemas["SleepTimer"],
            func=lambda p, c: _sleeptimer(p["seconds"], c),
            read_only=False, concurrent_safe=True,
        ),
    ]
    for td in _tool_defs:
        if td.name in FILE_PATH_FIELDS:
            td.func = _scoped_handler(td.name, td.func)
        register_tool(td)


_register_builtins()


# ── Extension tools (auto-discovery) ─────────────────────────────────────
# Each module self-registers its tools on import. Failures are best-effort.

_EXTENSION_MODULES = [
    "jjkingcode.memory.tools",
    "jjkingcode.multi_agent.tools",
    "jjkingcode.skill.tools",
    "jjkingcode.mcp_client.tools",
    "jjkingcode.task.tools",
]

for _mod_name in _EXTENSION_MODULES:
    try:
        __import__(_mod_name)
    except Exception:
        pass  # Extension loading is best-effort; never crash startup

from jjkingcode.multi_agent.tools import get_agent_manager as _get_agent_manager  # noqa: E402, F401

try:
    from jjkingcode.plugin.loader import register_plugin_tools as _reg_plugin_tools
    _reg_plugin_tools()
except Exception:
    pass   # Plugin loading is best-effort; never crash startup

try:
    from jjkingcode.checkpoint.hooks import install_hooks as _install_checkpoint_hooks
    _install_checkpoint_hooks()
except Exception:
    pass

# Sub-modules within tools/ package (self-registering on import)
for _sub in ("browser", "artifacts"):
    try:
        _il.import_module(f"jjkingcode.tools.{_sub}")
    except Exception:
        pass

# ── Plan mode tools (EnterPlanMode / ExitPlanMode) ────────────────────────


def _enter_plan_mode(params: dict, config: dict) -> str:
    if config.get("permission_mode") == "plan":
        return "Already in plan mode. Write your plan to the plan file, then call ExitPlanMode."

    from jjkingcode.common.plan import enter_plan_mode
    task_desc = params.get("task_description", "")
    plan_path = enter_plan_mode(config, task_desc)
    return (
        f"Plan mode activated. Plan file: {plan_path}\n"
        "Write your step-by-step plan to the plan file, then call ExitPlanMode when ready to implement."
    )


def _exit_plan_mode(params: dict, config: dict) -> str:
    if config.get("permission_mode") != "plan":
        return "Not in plan mode."
    from jjkingcode.common.plan import exit_plan_mode, get_plan_path
    plan_file = str(get_plan_path(config))
    plan_content = ""
    try:
        plan_content = _Path(plan_file).read_text(encoding="utf-8").strip()
    except Exception:
        plan_content = ""

    # Reject if plan file is effectively empty (only whitespace / top-level title)
    # A top-level title is exactly "# ..." (single #).  ## sections count as content.
    non_trivial_lines = [
        l for l in plan_content.splitlines()
        if l.strip() and not (l.strip().startswith("# ") and not l.strip().startswith("## "))
    ]
    if not non_trivial_lines:
        return (
            "Plan is empty — please write your step-by-step plan to the plan file "
            f"({plan_file}) before exiting plan mode."
        )

    exit_plan_mode(config)
    return (
        f"Plan mode exited. Resuming normal permissions.\n\n"
        f"Plan content:\n{plan_content}\n\n"
        "Wait for the user to approve the plan before executing any steps."
    )


_plan_schema_enter = {
    "name": "EnterPlanMode",
    "description": (
        "Switch to plan mode: read-only except for writing the plan file. "
        "Use this to analyze a task and write a step-by-step plan before executing."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "task_description": {
                "type": "string",
                "description": "Brief description of what you plan to do",
            },
        },
        "required": [],
    },
}
_plan_schema_exit = {
    "name": "ExitPlanMode",
    "description": "Exit plan mode and return to normal permissions to begin executing the plan.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
}

register_tool(ToolDef("EnterPlanMode", _plan_schema_enter, _enter_plan_mode,
                       read_only=True, concurrent_safe=False))
register_tool(ToolDef("ExitPlanMode",  _plan_schema_exit,  _exit_plan_mode,
                       read_only=False, concurrent_safe=False))
