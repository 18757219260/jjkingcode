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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Any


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
    "researcher": AgentDefinition(
        name="researcher",
        description="Research agent for exploring codebases and answering questions.",
        system_prompt=(
            "You are a research assistant focused on understanding codebases.\n"
            "- Read and analyze code thoroughly before answering\n"
            "- Provide factual, evidence-based answers\n"
            "- Cite specific file paths and line numbers\n"
            "- Be concise and focused\n"
        ),
        tools=["Read", "Glob", "Grep", "WebFetch", "WebSearch"],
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


def load_agent_definitions() -> Dict[str, AgentDefinition]:
    """Load all agent definitions: built-ins → user-level → project-level.

    Search paths:
      ~/.jjkingcode/agents/*.md   (user-level)
      .jjkingcode/agents/*.md     (project-level, overrides user)
    """
    defs: Dict[str, AgentDefinition] = dict(_BUILTIN_AGENTS)

    # User-level
    user_dir = Path.home() / ".jjkingcode" / "agents"
    if user_dir.is_dir():
        for p in sorted(user_dir.glob("*.md")):
            try:
                d = _parse_agent_md(p, source="user")
                defs[d.name] = d
            except Exception:
                pass

    # Project-level (overrides user)
    proj_dir = Path.cwd() / ".jjkingcode" / "agents"
    if proj_dir.is_dir():
        for p in sorted(proj_dir.glob("*.md")):
            try:
                d = _parse_agent_md(p, source="project")
                defs[d.name] = d
            except Exception:
                pass

    return defs


def get_agent_definition(name: str) -> Optional[AgentDefinition]:
    """Look up an agent definition by name. Returns None if not found."""
    return load_agent_definitions().get(name)


# ── SubAgentTask ───────────────────────────────────────────────────────────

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


def _create_worktree(base_dir: str) -> tuple:
    """Create a temporary git worktree.

    Returns:
        (worktree_path, branch_name)
    Raises:
        subprocess.CalledProcessError or OSError on failure.
    """
    branch = f"nano-agent-{uuid.uuid4().hex[:8]}"
    # mkdtemp gives us a path; remove the empty dir so git can create it
    wt_path = tempfile.mkdtemp(prefix="nano-agent-wt-")
    os.rmdir(wt_path)
    subprocess.run(
        ["git", "worktree", "add", "-b", branch, wt_path],
        cwd=base_dir, check=True, capture_output=True, text=True,
    )
    return wt_path, branch


def _remove_worktree(wt_path: str, branch: str, base_dir: str) -> None:
    """Remove a git worktree and delete its branch (best-effort)."""
    try:
        subprocess.run(
            ["git", "worktree", "remove", "--force", wt_path],
            cwd=base_dir, capture_output=True,
        )
    except Exception:
        pass
    try:
        subprocess.run(
            ["git", "branch", "-D", branch],
            cwd=base_dir, capture_output=True,
        )
    except Exception:
        pass


# ── Internal helpers ───────────────────────────────────────────────────────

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
    ):
        self.tasks: Dict[str, SubAgentTask] = {}
        self._by_name: Dict[str, str] = {}   # name → task_id
        self.max_concurrent = max_concurrent
        self.max_depth = max_depth
        self.global_max_concurrent = global_max_concurrent
        self._global_semaphore = (
            threading.BoundedSemaphore(global_max_concurrent)
            if global_max_concurrent and global_max_concurrent > 0
            else None
        )
        self._pools: Dict[int, ThreadPoolExecutor] = {}
        self._pool_lock = threading.Lock()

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
            tools:               optional explicit tool list overriding agent_def.tools
            permission_handler:  optional callback (PermissionRequest) -> bool for custom authorization
            result_extractor:    optional callable to parse final text into structured data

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

        self.tasks[task_id] = task
        if name:
            self._by_name[name] = task_id

        if depth >= self.max_depth:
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
                eff_config["model"] = agent_def.model
            if agent_def.system_prompt:
                eff_system = agent_def.system_prompt.rstrip() + "\n\n" + system_prompt

        # Tools: explicit parameter wins over agent_def.tools
        effective_tools = tools if tools is not None else (agent_def.tools if agent_def else None)
        if effective_tools is not None:
            eff_config["_allowed_tools"] = list(effective_tools)

        # Handle worktree isolation
        worktree_path = ""
        worktree_branch = ""
        base_dir = os.getcwd()

        if isolation == "worktree":
            git_root = _git_root(base_dir)
            if not git_root:
                task.status = "failed"
                task.result = "isolation='worktree' requires a git repository"
                return task
            try:
                worktree_path, worktree_branch = _create_worktree(git_root)
                task.worktree_path = worktree_path
                task.worktree_branch = worktree_branch
                notice = (
                    f"\n\n[Note: You are working in an isolated git worktree at "
                    f"{worktree_path} (branch: {worktree_branch}). "
                    f"Your changes are isolated from the main workspace at {git_root}. "
                    f"Commit your changes before finishing so they can be reviewed/merged.]"
                )
                prompt = prompt + notice
                eff_config["_worktree_cwd"] = worktree_path
            except Exception as e:
                task.status = "failed"
                task.result = f"Failed to create worktree: {e}"
                return task

        def _handle_event(event):
            from jjkingcode.core.agent import QuotaPause, RunFailure
            from jjkingcode.core.quota import QuotaExceeded
            if isinstance(event, QuotaPause):
                raise QuotaExceeded(event.reason, key=event.key, scope=event.scope, unit=event.unit, limit=event.limit)
            if isinstance(event, RunFailure):
                raise RuntimeError(event.reason)
            if event.__class__.__name__ == "PermissionRequest":
                if permission_handler is not None:
                    try:
                        event.granted = bool(permission_handler(event))
                    except Exception:
                        event.granted = False
                    return

                from jjkingcode.tools.permissions import auto_approve_on, is_always_allowed
                from jjkingcode.core import runtime
                ctx = runtime.get_ctx(eff_config)
                if (
                    auto_approve_on(eff_config)
                    or is_always_allowed(event.signature, eff_config)
                    or eff_config.get("permission_mode") in ("accept-all", "accept-edits")
                    or (event.signature and event.signature in ctx.approved_sigs)
                    or isolation == "worktree"
                    or eff_config.get("subagent_auto_approve", True)
                ):
                    event.granted = True
                    if event.signature:
                        ctx.approved_sigs.add(event.signature)
                else:
                    event.granted = False

        def _run():
            from jjkingcode.core import agent as _agent_mod; AgentState = _agent_mod.AgentState
            task.status = "running"
            acquired_global = False
            if self._global_semaphore is not None:
                self._global_semaphore.acquire()
                acquired_global = True
            try:
                state = AgentState()
                task.state = state
                gen = _agent_run(
                    prompt, state, eff_config, eff_system,
                    depth=depth + 1,
                    cancel_check=lambda: task._cancel_flag,
                )
                for _event in gen:
                    if task._cancel_flag:
                        break
                    _handle_event(_event)

                if task._cancel_flag:
                    task.status = "cancelled"
                    task.result = None
                else:
                    final_text = _extract_final_text(state.messages)
                    task.result = final_text
                    task.status = "completed"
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

                # Drain inbox: process any messages sent via SendMessage
                while not task._inbox.empty() and not task._cancel_flag:
                    inbox_msg = task._inbox.get_nowait()
                    task.status = "running"
                    gen2 = _agent_run(
                        inbox_msg, state, eff_config, eff_system,
                        depth=depth + 1,
                        cancel_check=lambda: task._cancel_flag,
                    )
                    for _ev in gen2:
                        if task._cancel_flag:
                            break
                        _handle_event(_ev)
                    if not task._cancel_flag:
                        task.result = _extract_final_text(state.messages)
                        task.status = "completed"

                # Update task token metrics
                task.total_input_tokens = state.total_input_tokens
                task.total_output_tokens = state.total_output_tokens
                task.total_cache_read_tokens = state.total_cache_read_tokens
                task.total_cache_write_tokens = state.total_cache_write_tokens
                task.turn_count = state.turn_count

                # Accumulate into parent state if provided
                if parent_state is not None:
                    parent_state.total_input_tokens += state.total_input_tokens
                    parent_state.total_output_tokens += state.total_output_tokens
                    parent_state.total_cache_read_tokens += state.total_cache_read_tokens
                    parent_state.total_cache_write_tokens += state.total_cache_write_tokens

            except Exception as e:
                task.status = "failed"
                task.result = f"Error: {e}"
            finally:
                if acquired_global and self._global_semaphore is not None:
                    self._global_semaphore.release()
                if worktree_path:
                    _remove_worktree(worktree_path, worktree_branch, base_dir)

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
        return list(self.tasks.values())

    def send_message(self, task_id_or_name: str, message: str) -> bool:
        """Send a message to a running background agent.

        The message is queued and the agent will process it after completing
        its current work.

        Args:
            task_id_or_name: task ID or the human-readable name passed to spawn()
            message:         message text to send

        Returns:
            True if the message was queued, False if task not found or already done.
        """
        # Resolve name → task_id
        task_id = self._by_name.get(task_id_or_name, task_id_or_name)
        task = self.tasks.get(task_id)
        if task is None:
            return False
        if task.status not in ("running", "pending"):
            return False
        task._inbox.put(message)
        return True

    def cancel(self, task_id: str) -> bool:
        """Request cancellation of a running task.

        Returns:
            True if the cancel flag was set, False if task not found or not running.
        """
        task = self.tasks.get(task_id)
        if task is None:
            return False
        if task.status == "running":
            task._cancel_flag = True
            return True
        return False

    def shutdown(self) -> None:
        """Cancel all running tasks and shut down the thread pools."""
        for task in self.tasks.values():
            if task.status == "running":
                task._cancel_flag = True
        with self._pool_lock:
            for pool in self._pools.values():
                pool.shutdown(wait=True)
