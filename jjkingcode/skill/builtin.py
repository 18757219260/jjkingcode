"""Built-in skills that ship with jjkingcode."""
from __future__ import annotations

from pathlib import Path

from jjkingcode.domains import agri_structed

from .loader import SkillDef, _parse_skill_file, register_builtin_skill

# ── /commit ────────────────────────────────────────────────────────────────

_COMMIT_PROMPT = """\
Review the current git state and create a well-structured commit.

## Steps

1. Run `git status` and `git diff --staged` to see what is staged.
   - If nothing is staged, run `git diff` to see unstaged changes, then stage relevant files.
2. Analyze the changes:
   - Summarize the nature of the change (feature, bug fix, refactor, docs, etc.)
   - Write a concise commit title (≤72 chars) focusing on *why*, not just *what*.
   - If multiple logical changes exist, ask the user whether to split them.
3. Create the commit:
   ```
   git commit -m "<title>"
   ```
   If additional context is needed, add a body separated by a blank line.
4. Print the commit hash and summary when done.

**Rules:**
- Never use `--no-verify`.
- Never commit files that likely contain secrets (.env, credentials, keys).
- Prefer imperative mood in the title: "Add X", "Fix Y", "Refactor Z".

User context: $ARGUMENTS
"""

_REVIEW_PROMPT = """\
Review the code or pull request and provide structured feedback.

## Steps

1. Understand the scope:
   - If a PR number or URL is given in $ARGUMENTS, use `gh pr view $ARGUMENTS --patch` to get the diff.
   - Otherwise, use `git diff main...HEAD` (or `git diff HEAD~1`) for local changes.
2. Analyze the diff:
   - Correctness: Are there bugs, edge cases, or logic errors?
   - Security: Injection, auth issues, exposed secrets, unsafe operations?
   - Performance: N+1 queries, unnecessary allocations, blocking calls?
   - Style: Does it follow existing conventions in the codebase?
   - Tests: Are new behaviors tested? Do existing tests cover the change?
3. Write a structured review:
   ```
   ## Summary
   One-line overview of what the change does.

   ## Issues
   - [CRITICAL/MAJOR/MINOR] Description and location

   ## Suggestions
   - Nice-to-have improvements

   ## Verdict
   APPROVE / REQUEST CHANGES / COMMENT
   ```
4. If changes are needed, list specific file:line references.

User context: $ARGUMENTS
"""


_GRILL_ME_PROMPT = """\
Conduct a focused interactive requirements interview before implementation until every key design decision is aligned.

## Rules
1. Explore first: if a question can be answered by inspecting workspace files (`Read`, `Glob`, `Grep`), check the codebase/files instead of asking the user.
2. Ask **ONE question at a time** using the `AskUserQuestion` tool so the user gets clickable Web option cards.
3. Put your recommended option first and prefix its label with `(推荐)`. Keep options concrete, mutually exclusive (or use `form` with `multiselect` when multiple selections apply), and include brief descriptions of trade-offs.
4. Walk down each branch of the decision tree in dependency order (root architectural decisions before details).
5. Stop interviewing once all material ambiguities are resolved, then output a concise summary of the aligned decisions and ask whether to enter `/plan` or begin execution.

Topic / user request: $ARGUMENTS
"""

_LEARN_PROMPT = """\
Reflect on the current conversation to distill reusable lessons, user preferences, corrections, or project rules worth remembering across future sessions.

## Steps
1. Review the conversation history for concrete corrections, domain constraints, recurring pitfalls, or workflow preferences. Ignore one-off transient details.
2. Call `MemorySearch` to check existing memories and avoid duplicating what is already stored.
3. If no durable new lessons are worth saving, tell the user clearly and stop.
4. Otherwise, call `AskUserQuestion` with a `form` containing a `multiselect` field listing each candidate memory item (`value`: short slug, `label`: concise title, `description`: type + summary of what will be saved) so the user can check which entries to keep.
5. Wait for the user's submission, then call `MemorySave` ONLY for the items the user checked. Report the saved memory names concisely.

Optional focus from user: $ARGUMENTS
"""

_HANDOFF_PROMPT = """\
Create a self-contained handoff brief summarizing the current session so work can continue cleanly in a brand-new conversation.

## Steps
1. Inspect active tasks (`TaskList`) and any key files mentioned in the conversation (`Read`/`Glob` only if needed to verify paths or exact status).
2. Produce a concise, high-signal Markdown handoff wrapped in the exact markers below so the Web workbench can attach a one-click "New Session with Handoff" action button:

<!-- HANDOFF_SUMMARY_START -->
### 会话交接摘要
- **当前目标**：...
- **已完成进展**：...
- **关键文件与产出**：（列出准确路径）
- **未决问题 / 风险**：...
- **下一步直接执行**：...
<!-- HANDOFF_SUMMARY_END -->

3. Keep the summary factual, grounded in observed session state, and free of filler.

Optional focus from user: $ARGUMENTS
"""


def _register_builtins() -> None:
    register_builtin_skill(SkillDef(
        name="commit",
        description="Review staged changes and create a well-structured git commit",
        triggers=["/commit"],
        tools=["Bash", "Read"],
        prompt=_COMMIT_PROMPT,
        file_path="<builtin>",
        when_to_use="Use when the user wants to commit changes. Triggers: '/commit', 'commit changes', 'make a commit'.",
        argument_hint="[optional context]",
        arguments=[],
        user_invocable=True,
        context="inline",
        source="builtin",
    ))

    register_builtin_skill(SkillDef(
        name="review",
        description="Review code changes or a pull request and provide structured feedback",
        triggers=["/review", "/review-pr"],
        tools=["Bash", "Read", "Grep"],
        prompt=_REVIEW_PROMPT,
        file_path="<builtin>",
        when_to_use="Use when the user wants a code review. Triggers: '/review', '/review-pr', 'review this PR'.",
        argument_hint="[PR number or URL]",
        arguments=["pr"],
        user_invocable=True,
        context="inline",
        source="builtin",
    ))

    register_builtin_skill(SkillDef(
        name="grill-me",
        description="逐题交互式需求访谈：通过前端选项卡片理清设计分支与边界后再行动",
        triggers=["/grill-me"],
        tools=["Read", "Glob", "Grep", "AskUserQuestion"],
        prompt=_GRILL_ME_PROMPT,
        file_path="<builtin>",
        when_to_use="Use when the user asks to be interviewed or wants interactive step-by-step requirement alignment. Triggers: '/grill-me'.",
        argument_hint="[需求或议题]",
        arguments=[],
        user_invocable=True,
        context="inline",
        source="builtin",
    ))

    register_builtin_skill(SkillDef(
        name="learn",
        description="复盘本会话纠正与经验：通过勾选卡片确认后沉淀为持久记忆",
        triggers=["/learn"],
        tools=["MemorySearch", "MemorySave", "AskUserQuestion"],
        prompt=_LEARN_PROMPT,
        file_path="<builtin>",
        when_to_use="Use when the user wants to distill session corrections or patterns into persistent memory. Triggers: '/learn'.",
        argument_hint="[聚焦主题]",
        arguments=[],
        user_invocable=True,
        context="inline",
        source="builtin",
    ))

    register_builtin_skill(SkillDef(
        name="handoff",
        description="生成结构化会话交接摘要，支持一键新建对话并带入上下文",
        triggers=["/handoff"],
        tools=["Read", "Glob", "Grep", "TaskList"],
        prompt=_HANDOFF_PROMPT,
        file_path="<builtin>",
        when_to_use="Use when the user wants to hand off the current conversation into a new session. Triggers: '/handoff'.",
        argument_hint="[交接重点]",
        arguments=[],
        user_invocable=True,
        context="inline",
        source="builtin",
    ))

    agri_path = Path(agri_structed.__file__).resolve().with_name("SKILL.md")
    agri_skill = _parse_skill_file(agri_path, source="builtin")
    if agri_skill is None or agri_skill.name != "agri-structed":
        raise RuntimeError(f"Missing or invalid built-in Skill: {agri_path}")
    register_builtin_skill(agri_skill)


_register_builtins()
