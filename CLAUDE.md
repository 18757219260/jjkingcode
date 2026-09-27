Add under a new ## Communication Style section.\n\nKeep responses concise by default: lead with the direct answer, use short sections or bullets, and provide deeper explanation only when requested.
Add under ## Workflow and Scope.\n\nBefore changing research plans, documents, or code scope, restate the requested deliverables and preserve every explicitly requested stage, method, and reference unless the user approves removing it.

## Task & Tool Delegation Policy (Model Tiering)

### 1. Main Agent Execution (Core Logic & Review)
The main agent directly owns all high-reasoning, architectural, and implementation tasks:
- System design, architectural choices, and feature implementation.
- Writing and modifying code files directly.
- Reviewing diagnostic summaries and test reports from subagents to determine subsequent actions.
- **Restriction**: Do NOT execute long-running test suites or verbose build/lint commands directly in the primary session.

### 2. Mandatory Haiku Subagent Delegation
Whenever testing, debugging, or routine scanning is needed, dispatch an isolated subagent using `model="haiku"` :
- **Test Execution**: Running `pytest`, `npm test`, build scripts, or type-checkers.
- **Log & Error Debugging**: Reading execution logs, parsing error stack traces, and localizing root causes.
- **Routine Scans**: File pattern search, grep queries, mock data generation, or mechanical boilerplate.

### 3. Subagent Reporting Contract
Subagents must keep the main context clean by returning ONLY a structured diagnostic summary:
- **Status**: [PASS | FAIL]
- **Failing Target**: [Test name / File path : Line number]
- **Root Cause**: [Concise 1-3 line error message or stack summary]
- Do NOT dump raw, verbose terminal output or stdout/stderr logs into the primary context.