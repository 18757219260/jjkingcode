"""Threaded sub-agent system for spawning nested agent loops."""
from __future__ import annotations

import os
import json
import threading
import uuid
import queue
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, Future
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


# ── Agent definition ───────────────────────────────────────────────────────

@dataclass
class AgentDefinition:
    """Definition for a specialized agent type."""
    name: str
    description: str = ""
    system_prompt: str = ""   # extra instructions prepended to the base system prompt
    model: str = ""            # model override; "" = inherit from parent
    tools: list = field(default_factory=list)   # empty list = all tools
    source: str = "user"       # "built-in" | "user" | "project"


# ── Built-in agent definitions ─────────────────────────────────────────────

_BUILTIN_AGENTS: Dict[str, AgentDefinition] = {
    "general-purpose": AgentDefinition(
        name="general-purpose",
        description=(
            "General-purpose agent for researching complex questions, "
            "searching for code, and executing multi-step tasks."
        ),
        system_prompt="",
        source="built-in",
    ),
    "coder": AgentDefinition(
        name="coder",
        description="Specialized coding agent for writing, reading, and modifying code.",
        system_prompt=(
            "You are a specialized coding assistant. Focus on:\n"
            "- Writing clean, idiomatic code\n"
            "- Reading and understanding existing code before modifying\n"
            "- Making minimal targeted changes\n"
            "- Never adding unnecessary features, comments, or error handling\n"
        ),
        source="built-in",
    ),
    "reviewer": AgentDefinition(
        name="reviewer",
        description="Code review agent analyzing quality, security, and correctness.",
        system_prompt=(
            "You are a code reviewer. Analyze code for:\n"
            "- Correctness and logic errors\n"
            "- Security vulnerabilities (injection, XSS, auth bypass, etc.)\n"
            "- Performance issues\n"
            "- Code quality and maintainability\n"
            "Be concise and specific. Categorize findings as: Critical | Warning | Suggestion.\n"
        ),
        tools=["Read", "Glob", "Grep"],
        source="built-in",
    ),
    "tester": AgentDefinition(
        name="tester",
        description="Testing agent that writes and runs tests.",
        system_prompt=(
            "You are a testing specialist. Your job:\n"
            "- Write comprehensive tests for the given code\n"
            "- Run existing tests and diagnose failures\n"
            "- Focus on edge cases and error conditions\n"
            "- Keep tests simple, readable, and fast\n"
        ),
        source="built-in",
    ),
}


# ── Loading agent definitions from .md files ──────────────────────────────

def _parse_agent_md(path: Path, source: str = "user") -> AgentDefinition:
    """Parse a .md file with optional YAML frontmatter into an AgentDefinition.

    File format:
        ---
        description: "Short description"
        model: claude-haiku-4-5-20251001
        tools: [Read, Write, Edit, Bash]
        ---

        System prompt body goes here...
    """
    try:
        content = path.read_text(encoding="utf-8")
    except Exception:
        content = path.read_text()
    name = path.stem
    description = ""
    model = ""
    tools: list = []

    from jjkingcode.common.frontmatter import parse_frontmatter
    fm, system_prompt_body = parse_frontmatter(content)
    if fm:
        description = str(fm.get("description", ""))
        model = str(fm.get("model", ""))
        raw_tools = fm.get("tools", [])
        if isinstance(raw_tools, list):
            tools = [str(t) for t in raw_tools]
        elif isinstance(raw_tools, str):
            # Handle "[Read, Write]" or "Read, Write" format
            s = raw_tools.strip("[]")
            tools = [t.strip() for t in s.split(",") if t.strip()]

    return AgentDefinition(
        name=name,
        description=description,
        system_prompt=system_prompt_body,
        model=model,
        tools=tools,
        source=source,
    )


_AGENT_DEFS_LOCK = threading.Lock()
_AGENT_DEFS_CACHE: tuple[tuple, Dict[str, AgentDefinition]] | None = None


def _dir_sig(directory: Path) -> tuple:
    if not directory.is_dir():
        return (str(directory), False, ())
    try:
        items = tuple(
            (p.name, p.stat().st_mtime_ns, p.stat().st_size)
            for p in sorted(directory.glob("*.md"))
        )
        return (str(directory), True, items)
    except OSError:
        return (str(directory), True, ())


def load_agent_definitions(project_root: Path | str | None = None) -> Dict[str, AgentDefinition]:
    """Load all agent definitions: built-ins → user-level → project-level.

    Search paths:
      ~/.jjkingcode/agents/*.md   (user-level)
      .jjkingcode/agents/*.md     (project-level, overrides user)
    """
    global _AGENT_DEFS_CACHE
    user_dir = Path.home() / ".jjkingcode" / "agents"
    base_root = Path(project_root) if project_root is not None else Path.cwd()
    proj_dir = base_root / ".jjkingcode" / "agents"
    sig = (_dir_sig(user_dir), _dir_sig(proj_dir))
    with _AGENT_DEFS_LOCK:
        if _AGENT_DEFS_CACHE is not None and _AGENT_DEFS_CACHE[0] == sig:
            return dict(_AGENT_DEFS_CACHE[1])

    defs: Dict[str, AgentDefinition] = dict(_BUILTIN_AGENTS)
    for directory, source in ((user_dir, "user"), (proj_dir, "project")):
        if directory.is_dir():
            for p in sorted(directory.glob("*.md")):
                try:
                    d = _parse_agent_md(p, source=source)
                    defs[d.name] = d
                except Exception:
                    pass

    with _AGENT_DEFS_LOCK:
        _AGENT_DEFS_CACHE = (sig, dict(defs))
    return defs


def get_agent_definition(name: str, *, project_root: Path | str | None = None) -> Optional[AgentDefinition]:
    """Look up an agent definition by name. Returns None if not found."""
    return load_agent_definitions(project_root=project_root).get(name)


# ── SubAgentTask ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class SubAgentStatus:
    """Lifecycle notification passed to a spawn() ``on_event`` observer."""
    status: str                   # running | completed | failed | cancelled


@dataclass
class SubAgentTask:
    """Represents a sub-agent task with lifecycle tracking."""
    id: str
    prompt: str
    status: str = "pending"       # pending | running | completed | failed | cancelled
    result: Optional[str] = None
    structured_result: Optional[Any] = None
    state: Optional[Any] = None
    depth: int = 0
    name: str = ""                # optional human-readable name (addressable by SendMessage)
    worktree_path: str = ""       # set if isolation="worktree"
    worktree_branch: str = ""     # set if isolation="worktree"
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cache_read_tokens: int = 0
    total_cache_write_tokens: int = 0
    turn_count: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    _cancel_flag: bool = False
    _accepting_messages: bool = True
    _future: Optional[Future] = field(default=None, repr=False)
    _inbox: Any = field(default_factory=queue.Queue, repr=False)  # for send_message


# ── Worktree helpers ───────────────────────────────────────────────────────

def _git_root(cwd: str) -> Optional[str]:
    """Return the git root directory for cwd, or None if not in a git repo."""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd, capture_output=True, text=True, check=True,
        )
        return r.stdout.strip()
    except Exception:
        return None


@dataclass(frozen=True)
class _Worktree:
    path: str
    branch: str
    repo: str
    baseline: str


def _create_worktree(base_dir: str) -> _Worktree:
    # Pin the checkout even if the parent moves HEAD while the child runs.
    baseline = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=base_dir,
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    branch = f"nano-agent-{uuid.uuid4().hex[:8]}"
    wt_path = tempfile.mkdtemp(prefix="nano-agent-wt-")
    os.rmdir(wt_path)
    subprocess.run(
        ["git", "worktree", "add", "-b", branch, wt_path, baseline],
        cwd=base_dir, check=True, capture_output=True, text=True,
    )
    return _Worktree(wt_path, branch, base_dir, baseline)


def _finish_worktree(worktree: _Worktree, task: SubAgentTask) -> str:
    """Discard only verified empty work, and report any remaining locations."""
    ref = f"refs/heads/{worktree.branch}"

    def git(*args, cwd=worktree.repo, check=True):
        return subprocess.run(["git", *args], cwd=cwd, check=check,
                              capture_output=True, text=True)

    def kept(reason: str) -> str:
        locations = [label for label in (
            f"worktree {task.worktree_path}" if task.worktree_path else "",
            f"branch {task.worktree_branch}" if task.worktree_branch else "",
        ) if label]
        return f"[Sub-agent work kept: {'; '.join(locations)}. {reason}]"

    try:
        if git("symbolic-ref", "HEAD", cwd=worktree.path).stdout.strip() != ref:
            return kept("HEAD has switched branches; review the worktree before cleanup.")
        if git("status", "--porcelain=v1", "--untracked-files=all", "--ignored=matching",
               "--ignore-submodules=none", cwd=worktree.path).stdout:
            return kept("The worktree contains uncommitted or ignored files.")
        tip = git("rev-parse", "--verify", ref).stdout.strip()
        ancestry = git("merge-base", "--is-ancestor", tip, worktree.baseline, check=False)
        if ancestry.returncode not in (0, 1):
            return kept("Could not verify the branch history; automatic cleanup was skipped.")

        # No --force: Git also checks for changes made after our inspection.
        git("worktree", "remove", worktree.path)
        task.worktree_path = ""
        if ancestry.returncode == 1:
            return kept("The branch contains commits not in the starting revision.")
        if git("rev-parse", "--verify", ref).stdout.strip() != tip:
            return kept("The branch moved during cleanup; it was not deleted.")
        # Non-forced deletion also protects branches checked out elsewhere.
        git("branch", "-d", worktree.branch)
        task.worktree_branch = ""
        return ""
    except (OSError, subprocess.SubprocessError):
        return kept("Git could not verify or complete cleanup; review the remaining locations.")


# ── Internal helpers ───────────────────────────────────────────────────────

def _delegated_tools(config: dict, role_tools: list | None, requested: list[str] | None) -> list[str] | None:
    """Intersect all tool limits; None is unrestricted, [] disables all tools."""
    from jjkingcode.tools.registry import intersect_tool_limits
    return intersect_tool_limits(config.get("_allowed_tools"), config.get("_active_tool_names"), role_tools, requested)


def _agent_run(prompt, state, config, system_prompt, depth=0, cancel_check=None):
    """Lazy-import wrapper to avoid circular dependency with agent module.

    Uses absolute import so this works whether called from inside or outside
    the multi_agent package (sys.path includes the project root).
    """
    from jjkingcode.core import agent as _agent_mod
    return _agent_mod.run(prompt, state, config, system_prompt, depth=depth, cancel_check=cancel_check)


def _extract_final_text(messages):
    """Walk backwards through messages, return first assistant content string."""
    for msg in reversed(messages):
        if msg.get("role") == "assistant" and msg.get("content"):
            return msg["content"]
    return None


# ── SubAgentManager ────────────────────────────────────────────────────────

class SubAgentManager:
    """Manages concurrent sub-agent tasks using thread pools partitioned by nesting depth."""

    def __init__(
        self,
        max_concurrent: int = 3,
        max_depth: int = 3,
        global_max_concurrent: Optional[int] = None,
        max_retained_tasks: int = 256,
    ):
        self.tasks: Dict[str, SubAgentTask] = {}
        self._by_name: Dict[str, str] = {}   # name → task_id
        self.max_concurrent = max_concurrent
        self.max_depth = max_depth
        self.global_max_concurrent = global_max_concurrent
        self._max_retained_tasks = max(1, int(max_retained_tasks))
        self._global_semaphore = (
            threading.BoundedSemaphore(global_max_concurrent)
            if global_max_concurrent and global_max_concurrent > 0
            else None
        )
        self._pools: Dict[int, ThreadPoolExecutor] = {}
        self._pool_lock = threading.Lock()
        self._state_lock = threading.Lock()

    def _get_pool_for_depth(self, depth: int) -> ThreadPoolExecutor:
        with self._pool_lock:
            if depth not in self._pools:
                self._pools[depth] = ThreadPoolExecutor(
                    max_workers=max(self.max_concurrent, 1),
                    thread_name_prefix=f"subagent-d{depth}",
                )
            return self._pools[depth]

    @property
    def _pool(self) -> ThreadPoolExecutor:
        """Backward-compatibility property exposing the root depth pool."""
        return self._get_pool_for_depth(0)

    def spawn(
        self,
        prompt: str,
        config: dict,
        system_prompt: str,
        depth: int = 0,
        agent_def: Optional[AgentDefinition | str] = None,
        subagent_type: Optional[str] = None,
        isolation: str = "",     # "" | "worktree"
        name: str = "",
        parent_state: Optional[Any] = None,
        context: Optional[dict] = None,
        tools: Optional[list[str]] = None,
        permission_handler: Optional[Callable[[Any], bool]] = None,
        result_extractor: Optional[Callable[[str], Any]] = None,
        on_event: Optional[Callable[["SubAgentTask", Any], None]] = None,
    ) -> SubAgentTask:
        """Spawn a new sub-agent task.

        Args:
            prompt:              user message for the sub-agent
            config:              agent configuration dict (copied before modification)
            system_prompt:        base system prompt
            depth:               current nesting depth (prevents infinite recursion)
            agent_def:           optional AgentDefinition or type name string
            subagent_type:       optional agent type name string (e.g. 'coder', 'reviewer')
            isolation:           "" for normal, "worktree" for isolated git worktree
            name:                optional human-readable name (addressable via SendMessage)
            parent_state:        optional parent AgentState for token accumulation
            context:             optional structured context dict (e.g. PlanningContext JSON)
            tools:                optional tool list that further narrows parent and role tools
            permission_handler:  trusted human approval callback for calls that require a decision.
                                 Without it, such requests are denied.
            result_extractor:    optional callable to parse final text into structured data
            on_event:            optional observer called with (task, event) for every native
                                 agent event and for SubAgentStatus lifecycle changes. It runs
                                 on the worker thread; exceptions are ignored.

        Returns:
            SubAgentTask tracking the spawned work.
        """
        task_id = uuid.uuid4().hex[:12]
        short_name = name or task_id[:8]
        task = SubAgentTask(id=task_id, prompt=prompt, depth=depth, name=short_name)
        if context:
            task.metadata["context"] = context
            prompt = f"[PlanningContext]\n{json.dumps(context, ensure_ascii=False, indent=2)}\n\n{prompt}"
            task.prompt = prompt

        with self._state_lock:
            self.tasks[task_id] = task
            if name:
                self._by_name[name] = task_id
            if len(self.tasks) > self._max_retained_tasks:
                for old_id, old_task in list(self.tasks.items()):
                    if len(self.tasks) <= self._max_retained_tasks:
                        break
                    if old_id != task_id and old_task.status not in ("pending", "running"):
                        self.tasks.pop(old_id, None)
                        if old_task.name and self._by_name.get(old_task.name) == old_id:
                            self._by_name.pop(old_task.name, None)

        if depth >= self.max_depth:
            task._accepting_messages = False
            task.status = "failed"
            task.result = f"Max depth ({self.max_depth}) exceeded"
            return task

        # Resolve agent_def if string or subagent_type passed
        if subagent_type and not agent_def:
            agent_def = get_agent_definition(subagent_type)
        elif isinstance(agent_def, str):
            agent_def = get_agent_definition(agent_def)

        # Build effective config and system prompt for this sub-agent
        eff_config = dict(config)
        eff_system = system_prompt

        if agent_def:
            if agent_def.model:
                from jjkingcode.core.providers import resolve_subagent_model
                eff_config["model"] = resolve_subagent_model(agent_def.model, eff_config)
                eff_config.pop("_provider_name", None)
            if agent_def.system_prompt:
                eff_system = agent_def.system_prompt.rstrip() + "\n\n" + system_prompt

        role_tools = (agent_def.tools or None) if agent_def else None
        effective_tools = _delegated_tools(eff_config, role_tools, tools)
        eff_config.pop("_active_tool_names", None)
        if effective_tools is not None:
            eff_config["_allowed_tools"] = effective_tools

        worktree = None
        if isolation == "worktree":
            if eff_config.get("permission_mode") == "plan":
                task.status = "failed"
                task.result = "Cannot create an agent worktree in plan mode."
                return task
            if eff_config.get("allowed_root"):
                task.status = "failed"
                task.result = "Cannot create an external agent worktree with a fixed allowed_root. Use the existing scoped workspace."
                return task
            git_root = _git_root(eff_config.get("_worktree_cwd") or os.getcwd())
            if not git_root:
                task.status = "failed"
                task.result = "isolation='worktree' requires a git repository"
                return task
            try:
                worktree = _create_worktree(git_root)
                task.worktree_path = worktree.path
                task.worktree_branch = worktree.branch
                prompt += (
                    f"\n\n[Note: You are working in the git worktree {worktree.path} "
                    f"(branch: {worktree.branch}). Work in this copy. Uncommitted changes "
                    "and new commits will be kept for review; commit only if requested.]"
                )
                eff_config["_worktree_cwd"] = worktree.path
            except (OSError, subprocess.SubprocessError) as e:
                task.status = "failed"
                task.result = f"Failed to create worktree: {e}"
                return task

        denials: dict[str, str] = {}

        def _notify(event):
            if on_event is None:
                return
            try:
                on_event(task, event)
            except Exception:
                pass

        def _handle_event(event):
            from jjkingcode.core.agent import PermissionRequest, QuotaPause, RunFailure
            from jjkingcode.core.quota import QuotaExceeded
            if isinstance(event, QuotaPause):
                raise QuotaExceeded(event.reason, key=event.key, scope=event.scope, unit=event.unit, limit=event.limit)
            if isinstance(event, RunFailure):
                raise RuntimeError(event.reason)
            if not isinstance(event, PermissionRequest):
                return

            # The native loop already applied inherited permissions. This event
            # is a request for a real decision, not another chance to auto-approve.
            event.granted = False
            if permission_handler is None:
                event.denial_reason = "subagent_confirmation_required"
                reason = "no human approval channel"
            else:
                try:
                    event.granted = permission_handler(event) is True
                    reason = "not approved"
                except Exception:
                    event.granted = False
                    event.denial_reason = "subagent_approval_failed"
                    reason = "approval handler failed"
            if not event.granted and len(denials) < 20:
                name = event.tool_name or event.signature.partition(":")[0] or "tool"
                denials[name] = reason

        def _run():
            from jjkingcode.core.agent import AgentState
            task.status = "running"
            _notify(SubAgentStatus("running"))
            final_status = "failed"
            acquired_global = False
            if self._global_semaphore is not None:
                self._global_semaphore.acquire()
                acquired_global = True
            try:
                state = AgentState()
                task.state = state

                def run_prompt(message):
                    with closing(_agent_run(message, state, eff_config, eff_system,
                                            depth=depth + 1, cancel_check=lambda: task._cancel_flag)) as events:
                        for event in events:
                            if task._cancel_flag:
                                break
                            _handle_event(event)
                            _notify(event)

                run_prompt(prompt)
                if task._cancel_flag:
                    final_status = "cancelled"
                    task.result = None
                else:
                    final_text = _extract_final_text(state.messages)
                    task.result = final_text
                    final_status = "completed"
                    if final_text:
                        if result_extractor is not None:
                            try:
                                task.structured_result = result_extractor(final_text)
                            except Exception:
                                task.structured_result = None
                        else:
                            # Graceful auto-extraction of fenced or bare JSON
                            cleaned = final_text.strip()
                            if cleaned.startswith("```json") and cleaned.endswith("```"):
                                cleaned = cleaned[7:-3].strip()
                            elif cleaned.startswith("```") and cleaned.endswith("```"):
                                cleaned = cleaned[3:-3].strip()
                            if (cleaned.startswith("{") and cleaned.endswith("}")) or \
                               (cleaned.startswith("[") and cleaned.endswith("]")):
                                try:
                                    task.structured_result = json.loads(cleaned)
                                except Exception:
                                    task.structured_result = None

                # Drain inbox atomically with closing message acceptance.
                while True:
                    with self._state_lock:
                        if task._cancel_flag or task._inbox.empty():
                            task._accepting_messages = False
                            break
                        next_msg = task._inbox.get_nowait()
                    run_prompt(next_msg)
                    if not task._cancel_flag:
                        task.result = _extract_final_text(state.messages)
                if task._cancel_flag:
                    final_status = "cancelled"

                # Update task token metrics
                task.total_input_tokens = state.total_input_tokens
                task.total_output_tokens = state.total_output_tokens
                task.total_cache_read_tokens = state.total_cache_read_tokens
                task.total_cache_write_tokens = state.total_cache_write_tokens
                task.turn_count = state.turn_count

                # Accumulate into parent state if provided (thread-safe across sibling workers)
                if parent_state is not None:
                    with self._state_lock:
                        parent_state.total_input_tokens += state.total_input_tokens
                        parent_state.total_output_tokens += state.total_output_tokens
                        parent_state.total_cache_read_tokens += state.total_cache_read_tokens
                        parent_state.total_cache_write_tokens += state.total_cache_write_tokens

            except Exception as e:
                final_status = "failed"
                task.result = f"Error: {e}"
            finally:
                if acquired_global and self._global_semaphore is not None:
                    self._global_semaphore.release()
                notes = []
                if denials:
                    blocked = "; ".join(f"{name}: {reason}" for name, reason in denials.items())
                    notes.append(f"[Sub-agent requests not executed: {blocked}.]")
                if worktree is not None:
                    kept = _finish_worktree(worktree, task)
                    if kept:
                        notes.append(kept)
                if notes:
                    task.result = "\n\n".join(filter(None, [task.result, *notes]))
                with self._state_lock:
                    task._accepting_messages = False
                    task.status = final_status
                _notify(SubAgentStatus(final_status))

        pool = self._get_pool_for_depth(depth)
        task._future = pool.submit(_run)
        return task

    def wait(self, task_id: str, timeout: float = None) -> Optional[SubAgentTask]:
        """Block until a task completes or timeout expires.

        Returns:
            The task, or None if task_id is unknown.
        """
        task = self.tasks.get(task_id)
        if task is None:
            return None
        if task._future is not None:
            try:
                task._future.result(timeout=timeout)
            except Exception:
                pass
        return task

    def get_result(self, task_id: str) -> Optional[str]:
        """Return the result string for a completed task, or None."""
        task = self.tasks.get(task_id)
        return task.result if task else None

    def list_tasks(self) -> List[SubAgentTask]:
        """Return all tracked tasks."""
        with self._state_lock:
            return list(self.tasks.values())

    def send_message(self, task_id_or_name: str, message: str) -> bool:
        """Send a message to a running background agent."""
        with self._state_lock:
            task_id = self._by_name.get(task_id_or_name, task_id_or_name)
            task = self.tasks.get(task_id)
            if task is None or not task._accepting_messages or task.status not in ("running", "pending"):
                return False
            task._inbox.put(message)
            return True

    def cancel(self, task_id: str) -> bool:
        """Request cancellation of a running task."""
        with self._state_lock:
            task = self.tasks.get(task_id)
            if task is None:
                return False
            if task.status == "running":
                task._cancel_flag = True
                return True
            return False

    def shutdown(self) -> None:
        """Cancel all running tasks and shut down the thread pools."""
        with self._state_lock:
            tasks = list(self.tasks.values())
        for task in tasks:
            if task.status == "running":
                task._cancel_flag = True
        with self._pool_lock:
            for pool in self._pools.values():
                pool.shutdown(wait=True)
