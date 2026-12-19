"""tools_security.py — Path-traversal guard and bash safety check."""
from __future__ import annotations

import hashlib
import os
import shlex
from dataclasses import dataclass
from pathlib import Path

# ── Read-only shell vocabulary ────────────────────────────────────────────
#
# A command is auto-approved (no permission prompt) only when *every* segment
# of the pipeline is a known read-only invocation.  The classification is by
# parsed program name — not a string prefix — so `lsof` can never satisfy an
# `ls` rule and `rm` can never hide behind a leading `echo`.
#
# Three ways a segment can qualify:
#   1. the program is in _READ_ONLY_COMMANDS (plus its per-command flag guard)
#   2. the program is in _READ_ONLY_SUBCOMMANDS and its subcommand is listed
#   3. the invocation is nothing but an info flag (`--version`, `--help`)
#
# Anything else prompts.  Deliberately NOT here: interpreters (python, node,
# ruby, perl, sh), build/test runners (make, pytest, npm run), and anything
# that takes a user-supplied program to run (xargs, env VAR=…, timeout).
# Those execute arbitrary code, which is exactly what the prompt is for.

_READ_ONLY_COMMANDS = frozenset({
    # filesystem inspection
    "ls", "ll", "pwd", "stat", "file", "tree", "realpath", "readlink",
    "basename", "dirname", "du", "df", "mountpoint",
    # file contents
    "cat", "head", "tail", "nl", "wc", "od", "xxd", "strings", "base64",
    "md5sum", "sha1sum", "sha256sum", "sha512sum", "cksum",
    "diff", "cmp", "comm",
    # text processing (pipeline members)
    "sort", "uniq", "cut", "tr", "rev", "fold", "paste", "join", "column",
    "jq", "yq", "sed", "grep", "egrep", "fgrep", "rg", "ag", "fd", "find",
    # environment / system introspection
    "echo", "printf", "date", "cal", "uptime", "hostname", "uname",
    "whoami", "id", "groups", "which", "type", "command", "env", "printenv",
    "locale", "nproc", "arch", "lscpu", "lsblk", "free", "ps", "top",
    "netstat", "ss", "lsof", "ulimit", "tty",
    # archives — listing only (see _COMMAND_FLAG_GUARDS)
    "tar", "unzip", "zipinfo", "gunzip", "zcat",
    # network — header-only fetches (see _COMMAND_FLAG_GUARDS)
    "curl",
})

# program → subcommands that only read state.
_READ_ONLY_SUBCOMMANDS = {
    "git": frozenset({
        "log", "status", "diff", "show", "branch", "remote", "tag", "blame",
        "describe", "rev-parse", "rev-list", "ls-files", "ls-tree", "ls-remote",
        "cat-file", "shortlog", "whatchanged", "reflog", "count-objects",
        "grep", "annotate", "verify-commit", "check-ignore",
        "config", "stash", "worktree", "submodule", "bisect", "notes",
    }),
    "docker":  frozenset({"ps", "images", "image", "logs", "inspect", "version",
                          "info", "top", "stats", "port", "diff", "history"}),
    "podman":  frozenset({"ps", "images", "logs", "inspect", "version", "info"}),
    "kubectl": frozenset({"get", "describe", "logs", "top", "version",
                          "explain", "api-resources", "api-versions",
                          "cluster-info"}),
    "npm":     frozenset({"ls", "list", "view", "info", "outdated", "why", "ping"}),
    "pnpm":    frozenset({"ls", "list", "outdated", "why"}),
    "yarn":    frozenset({"list", "info", "why", "outdated"}),
    "pip":     frozenset({"show", "list", "freeze", "check"}),
    "pip3":    frozenset({"show", "list", "freeze", "check"}),
    "uv":      frozenset({"tree", "version"}),
    "cargo":   frozenset({"metadata", "tree", "search", "verify-project"}),
    "go":      frozenset({"list", "env", "version", "doc"}),
    "brew":    frozenset({"list", "info", "outdated", "config", "--version"}),
    "systemctl": frozenset({"status", "list-units", "list-unit-files", "show",
                            "is-active", "is-enabled", "cat"}),
    "poetry":  frozenset({"show", "check", "env"}),
    "conda":   frozenset({"list", "info", "env"}),
}

_GIT_BRANCH_MUTATING_EXACT = frozenset({
    "-d", "-D", "-m", "-M", "-c", "-C",
    "--delete", "--move", "--copy", "--edit-description",
    "--set-upstream-to", "--unset-upstream", "-u", "-f", "--force",
})
_GIT_BRANCH_MUTATING_PREFIXES = ("-d", "-D", "-m", "-M", "-c", "-C", "--set-upstream-to=")
_GIT_BRANCH_FILTER_VALUE_FLAGS = frozenset({
    "--contains", "--no-contains", "--merged", "--no-merged",
    "--points-at", "--format", "--sort",
})
_GIT_TAG_MUTATING_EXACT = frozenset({
    "-d", "--delete", "-a", "--annotate", "-s", "--sign", "-u", "-f", "--force",
})
_GIT_TAG_MUTATING_PREFIXES = ("-d", "-a", "-s", "-u", "-f")


def _guard_git_branch(args: list[str]) -> bool:
    has_list_flag = False
    positional: list[str] = []
    skip_next = False
    for a in args:
        if skip_next:
            skip_next = False
            continue
        if a in _GIT_BRANCH_MUTATING_EXACT or a.startswith(_GIT_BRANCH_MUTATING_PREFIXES):
            return False
        if a.startswith("-") and not a.startswith("--") and any(ch in a[1:] for ch in "dDmMcCuf"):
            return False
        if a in ("-l", "--list"):
            has_list_flag = True
            continue
        if a.startswith("-"):
            if a in _GIT_BRANCH_FILTER_VALUE_FLAGS:
                skip_next = True
            continue
        positional.append(a)
    return not positional or has_list_flag


def _guard_git_tag(args: list[str]) -> bool:
    has_positional = False
    has_read_flag = False
    for a in args:
        if a in _GIT_TAG_MUTATING_EXACT or a.startswith(_GIT_TAG_MUTATING_PREFIXES):
            return False
        if a in ("-l", "--list", "-v", "--verify"):
            has_read_flag = True
        elif not a.startswith("-"):
            has_positional = True
    return not has_positional or has_read_flag


def _guard_git_remote(args: list[str]) -> bool:
    for a in args:
        if not a.startswith("-"):
            return a in ("show", "get-url")
    return True


# Subcommands that are read-only only with the right flag.
_SUBCOMMAND_FLAG_GUARDS = {
    ("git", "config"):    lambda args: any(a in ("--get", "--get-all", "--list", "-l",
                                                 "--get-regexp") for a in args),
    ("git", "stash"):     lambda args: bool(args) and args[0] in ("list", "show"),
    ("git", "worktree"):  lambda args: bool(args) and args[0] == "list",
    ("git", "submodule"): lambda args: bool(args) and args[0] in ("status", "summary"),
    ("git", "bisect"):    lambda args: bool(args) and args[0] in ("log", "view"),
    ("git", "notes"):     lambda args: bool(args) and args[0] in ("list", "show"),
    ("git", "branch"):    _guard_git_branch,
    ("git", "tag"):       _guard_git_tag,
    ("git", "remote"):    _guard_git_remote,
    ("docker", "image"):  lambda args: bool(args) and args[0] in ("ls", "list",
                                                                  "inspect", "history"),
    ("conda", "env"):     lambda args: bool(args) and args[0] == "list",
    ("poetry", "env"):    lambda args: bool(args) and args[0] in ("info", "list"),
}

# Flags that turn an otherwise read-only command into a mutating one.
_FIND_BANNED = frozenset({
    "-delete", "-exec", "-execdir", "-ok", "-okdir",
    "-fprint", "-fprint0", "-fprintf", "-fls",
})


def _guard_find(args: list[str]) -> bool:
    return not any(a in _FIND_BANNED for a in args)


def _guard_no_flags(banned: set[str]):
    short_chars = {b[1] for b in banned if b.startswith("-") and not b.startswith("--") and len(b) == 2}

    def guard(args: list[str]) -> bool:
        for a in args:
            if a in banned or a.split("=", 1)[0] in banned:
                return False
            if short_chars and a.startswith("-") and not a.startswith("--"):
                if any(ch in short_chars for ch in a[1:]):
                    return False
        return True

    return guard


def _is_safe_sed_script(script: str) -> bool:
    """Reject sed command execution (`e`) and file writes (`w`/`W`) fail-closed."""
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        if ch in " \t\r\n;{}":
            i += 1
            continue
        if ch == "#":
            nl = script.find("\n", i)
            if nl < 0:
                break
            i = nl + 1
            continue
        # Skip optional sed addresses: numbers, $, +, ~, ,, !, /re/, \<d>re<d>
        while i < n:
            c = script[i]
            if c in " \t":
                i += 1
            elif c.isdigit() or c in "$,+~!":
                i += 1
            elif c == "/":
                i += 1
                while i < n:
                    if script[i] == "\\":
                        i += 2
                    elif script[i] == "/":
                        i += 1
                        break
                    else:
                        i += 1
                else:
                    return False
            elif c == "\\" and i + 1 < n and script[i + 1] not in "\r\n":
                delim = script[i + 1]
                i += 2
                while i < n:
                    if script[i] == "\\":
                        i += 2
                    elif script[i] == delim:
                        i += 1
                        break
                    else:
                        i += 1
                else:
                    return False
            else:
                break
        if i >= n:
            break
        cmd = script[i]
        if cmd in " \t\r\n;{}":
            continue
        if cmd in ("e", "w", "W"):
            return False
        i += 1
        if cmd in ("s", "y"):
            if i >= n:
                return False
            delim = script[i]
            i += 1
            for _ in range(2):
                while i < n:
                    if script[i] == "\\":
                        i += 2
                    elif script[i] == delim:
                        i += 1
                        break
                    else:
                        i += 1
                else:
                    return False
            if cmd == "s":
                while i < n and script[i] not in ";}\r\n":
                    if script[i] in ("e", "w", "W"):
                        return False
                    i += 1
        elif cmd in (":", "b", "t", "T"):
            while i < n and script[i] not in ";}\r\n":
                i += 1
        elif cmd in ("a", "i", "c"):
            while i < n:
                if script[i] == "\\" and i + 1 < n and script[i + 1] == "\n":
                    i += 2
                    continue
                if script[i] == "\n":
                    i += 1
                    break
                i += 1
        elif cmd in ("r", "R"):
            return False
        else:
            # Simple commands (p, d, D, n, N, g, G, h, H, x, l, q, Q, =, P, z, etc.)
            pass
    return True


_SED_BANNED_LONG = frozenset({"--in-place", "--separate", "--file"})


def _guard_sed(args: list[str]) -> bool:
    """Block in-place edits, external script files, and e/w/W/r/R commands."""
    banned_long = _SED_BANNED_LONG
    scripts: list[str] = []
    positionals: list[str] = []
    expect_expr = False
    after_double_dash = False
    for a in args:
        if expect_expr:
            scripts.append(a)
            expect_expr = False
            continue
        if after_double_dash:
            positionals.append(a)
            continue
        if a == "--":
            after_double_dash = True
            continue
        if a.startswith("--"):
            opt = a.split("=", 1)[0]
            if opt in banned_long:
                return False
            if a == "--expression":
                expect_expr = True
            elif a.startswith("--expression="):
                scripts.append(a.split("=", 1)[1])
            continue
        if a.startswith("-") and a != "-":
            flags = a[1:]
            for idx, ch in enumerate(flags):
                if ch in ("i", "s", "f"):
                    return False
                if ch == "e":
                    tail = flags[idx + 1:]
                    if tail:
                        scripts.append(tail)
                    else:
                        expect_expr = True
                    break
            continue
        positionals.append(a)
    if expect_expr:
        return False
    if not scripts:
        if not positionals:
            return False
        scripts.append(positionals[0])
    return all(_is_safe_sed_script(s) for s in scripts)


_TAR_BANNED_LONG = frozenset({
    "--extract", "--get", "--create", "--append", "--update", "--delete",
    "--to-command", "--checkpoint-action", "--rsh-command",
    "--use-compress-program", "--info-script", "--new-volume-script",
})


def _matches_banned_long(flag: str, banned: frozenset[str], min_prefix: int = 5) -> bool:
    if flag in banned:
        return True
    if len(flag) >= min_prefix:
        return any(item.startswith(flag) for item in banned)
    return False


def _guard_tar(args: list[str]) -> bool:
    has_list = False
    for idx, a in enumerate(args):
        if a == "--":
            break
        if idx == 0 and not a.startswith("-") and a:
            # Traditional tar clustered flags without leading dash (e.g. `tar xf ...`)
            if any(ch in "xcruIF" for ch in a):
                return False
            if "t" in a:
                has_list = True
            continue
        if a in ("-t", "--list"):
            has_list = True
        elif a.startswith("--"):
            flag = a.split("=", 1)[0]
            if _matches_banned_long(flag, _TAR_BANNED_LONG):
                return False
            if flag == "--list":
                has_list = True
        elif a.startswith("-") and a != "-":
            if any(ch in "xcruIF" for ch in a[1:]):
                return False
            if "t" in a[1:]:
                has_list = True
    return has_list


_RG_BANNED = frozenset({"--pre", "--pre-glob"})
_SORT_BANNED = frozenset({"--output", "--compress-program"})
_XXD_VALUE_FLAGS = frozenset({"-c", "-g", "-l", "-o", "-s"})
_XXD_VALUE_LONG = frozenset({"--cols", "--groupsize", "--len", "--offset", "--seek"})
_XXD_BANNED_LONG = frozenset({"--revert", "--include"})


def _guard_rg(args: list[str]) -> bool:
    for a in args:
        if a == "--":
            break
        if a.startswith("--"):
            if _matches_banned_long(a.split("=", 1)[0], _RG_BANNED, min_prefix=5):
                return False
    return True


def _guard_sort(args: list[str]) -> bool:
    for a in args:
        if a == "--":
            break
        if a in ("-o", "--output"):
            return False
        if a.startswith("--"):
            if _matches_banned_long(a.split("=", 1)[0], _SORT_BANNED, min_prefix=5):
                return False
        elif a.startswith("-") and a != "-":
            if "o" in a[1:]:
                return False
    return True


def _guard_xxd(args: list[str]) -> bool:
    # Second positional argument in xxd is an output file path.
    value_flags = _XXD_VALUE_FLAGS
    value_long = _XXD_VALUE_LONG
    positionals = 0
    skip_next = False
    end_opts = False
    for a in args:
        if skip_next:
            skip_next = False
            continue
        if not end_opts:
            if a == "--":
                end_opts = True
                continue
            if a.startswith("--"):
                flag = a.split("=", 1)[0]
                if _matches_banned_long(flag, _XXD_BANNED_LONG, min_prefix=5):
                    return False
                if flag in value_long and "=" not in a:
                    skip_next = True
                continue
            if a.startswith("-") and a != "-":
                if any(ch in "ri" for ch in a[1:]):
                    return False
                if a in value_flags:
                    skip_next = True
                continue
        positionals += 1
        if positionals > 1:
            return False
    return True


def _guard_gunzip(args: list[str]) -> bool:
    for a in args:
        if a == "--":
            break
        if a in ("-c", "--stdout", "--to-stdout", "-l", "--list", "-t", "--test"):
            return True
        if a.startswith("-") and not a.startswith("--") and any(ch in "clt" for ch in a[1:]):
            return True
    return False


_CURL_BANNED_LONG = frozenset({
    "--output", "--remote-name", "--remote-name-all", "--output-dir", "--create-dirs",
    "--data", "--data-ascii", "--data-binary", "--data-raw", "--data-urlencode", "--json",
    "--form", "--form-string", "--request", "--upload-file",
    "--config", "--dump-header", "--cookie-jar", "--cookie",
    "--trace", "--trace-ascii", "--stderr", "--write-out", "--next",
    "--netrc-file", "--unix-socket", "--abstract-unix-socket",
    "--proxy", "--proxy-user", "--user", "--oauth2-bearer", "--url-query",
})
_CURL_BANNED_SHORT = frozenset("oOdFXTKDcbwxUu")


def _guard_curl(args: list[str]) -> bool:
    has_head = False
    for a in args:
        if a in ("-I", "--head"):
            has_head = True
        elif a.startswith("--"):
            if a.split("=", 1)[0] in _CURL_BANNED_LONG:
                return False
        elif a.startswith("-") and a != "-":
            if any(ch in _CURL_BANNED_SHORT for ch in a[1:]):
                return False
            if "I" in a[1:]:
                has_head = True
    return has_head


_COMMAND_FLAG_GUARDS = {
    "find":  _guard_find,
    "fd":    _guard_no_flags({"-x", "--exec", "-X", "--exec-batch"}),
    "rg":    _guard_rg,
    "sed":   _guard_sed,
    "sort":  _guard_sort,
    "xxd":   _guard_xxd,
    "yq":    _guard_no_flags({"-i", "--inplace"}),
    # archives: listing / stdout / test only
    "tar":   _guard_tar,
    "gunzip": _guard_gunzip,
    "unzip": lambda args: any(a in ("-l", "-v", "-t") for a in args),
    # network: header-only requests, never a body fetch or an -o download
    "curl":  _guard_curl,
    # `top` must be in batch mode or it never exits
    "top":   lambda args: any(a.startswith("-b") for a in args),
    # `env` alone prints the environment; `env FOO=1 cmd` runs a command
    "env":   lambda args: not args,
    "command": lambda args: bool(args) and args[0] in ("-v", "-V"),
    "type":  lambda args: True,
    "ulimit": lambda args: not args or args == ['-a'],
}

# Never auto-approved, even as a pipeline member: these run whatever they are
# handed, so no argument inspection makes them safe.
_NEVER_SAFE = frozenset({
    "sudo", "doas", "su", "sh", "bash", "zsh", "fish", "dash", "ksh",
    "eval", "exec", "source", ".", "xargs", "nohup", "setsid", "timeout",
    "watch", "nice", "ionice", "strace", "ltrace", "gdb", "awk", "gawk",
    "mawk", "perl", "python", "python3", "ruby", "node", "php", "tee",
    "ssh", "scp", "rsync", "make", "cmake", "ninja", "npx", "pipx",
})

# An invocation that is nothing but one of these is always safe, whatever the
# program — `python --version` tells you a version, it does not run your code.
# Long forms only, plus `-V`: the single-letter short flags are too ambiguous
# to trust across unknown programs (`-v` is verbose for most commands, and
# `shutdown -h` halts the machine rather than printing help).
_INFO_ONLY_FLAGS = frozenset({"--version", "-V", "--help", "--usage",
                              "version", "help"})

# Shell control and state commands are not independent reusable operations.
_SHELL_STATE_COMMANDS = frozenset({
    '!', '.', ':', 'alias', 'bg', 'bind', 'break', 'builtin', 'case', 'cd', 'continue',
    'declare', 'disown', 'do', 'done', 'elif', 'else', 'enable', 'esac', 'eval', 'exec',
    'exit', 'export', 'fg', 'fi', 'for', 'function', 'getopts', 'hash', 'if', 'let',
    'local', 'logout', 'mapfile', 'pushd', 'popd', 'read', 'readarray', 'readonly',
    'return', 'select', 'set', 'shift', 'shopt', 'source', 'suspend', 'then', 'times',
    'trap', 'typeset', 'umask', 'unalias', 'unset', 'until', 'wait', 'while',
})
_NO_REMEMBER = _SHELL_STATE_COMMANDS | frozenset({
    'command', 'env', 'ulimit', 'sudo', 'doas', 'su', 'sh', 'bash', 'zsh', 'fish', 'dash', 'ksh',
})
_SYSTEM_BIN_DIRS = frozenset({'/bin', '/sbin', '/usr/bin', '/usr/sbin', '/usr/local/bin', '/usr/local/sbin'})
BASH_GRANT_PREFIX = 'Bash:v2:'


@dataclass(frozen=True)
class _ShellSegment:
    source: str
    words: list[str]


def _shell_segments(command: str) -> list[_ShellSegment] | None:
    """Recognize only literal POSIX command lists; do not guess shell grammar."""
    if (os.name != 'posix' or not isinstance(command, str) or not command
            or len(command) > 65536 or '\0' in command):
        return None
    source = command.strip(' \t\n')
    segments = []

    def append_segment(start, end):
        part = source[start:end].strip(' \t')
        if not part or len(segments) >= 64:
            return False
        try:
            words = shlex.split(part, comments=False, posix=True)
        except ValueError:
            return False
        if not words:
            return False
        segments.append(_ShellSegment(part, words))
        return True

    start = i = 0
    quote = ''
    while i < len(source):
        c = source[i]
        if quote == "'":
            if c == quote:
                quote = ''
        elif c == '\\':
            if i + 1 == len(source) or source[i + 1] in '\r\n':
                return None
            i += 1  # preserve the escape for the word lexer
        elif c in '$`':
            return None  # expansion or substitution outside literal single quotes
        elif quote:
            if c == quote:
                quote = ''
        elif c in "\"'":
            quote = c
        elif c in '#<>()[]{}*?~\r':
            return None  # redirects, comments, grouping and dynamic shell words
        elif c in ';&|\n':
            next_char = source[i + 1:i + 2]
            if c == '&' and next_char != '&':
                return None
            if not append_segment(start, i):
                return None
            if c in '&|' and next_char == c:
                i += 1
            start = i + 1
        i += 1
    if quote or not append_segment(start, len(source)):
        return None
    return segments


_SUBCOMMAND_GLOBAL_VALUE_FLAGS = frozenset({
    "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--context", "-n",
})


_FILE_ARG_COMMANDS = frozenset({
    "cat", "head", "tail", "nl", "wc", "od", "xxd", "strings", "base64",
    "md5sum", "sha1sum", "sha256sum", "sha512sum", "cksum",
    "diff", "cmp", "comm", "sort", "uniq", "cut", "tr", "rev", "fold",
    "paste", "join", "column", "jq", "yq", "sed", "grep", "egrep",
    "fgrep", "rg", "ag", "tar", "unzip", "zipinfo", "gunzip", "zcat",
})
_SECRET_BASENAMES = frozenset({
    "web_secret", "web.db", "web.db-wal", "web.db-shm",
    "agri.sqlite3", "agri.sqlite3-wal", "agri.sqlite3-shm",
    "review_drafts.sqlite3", "review_drafts.sqlite3-wal", "review_drafts.sqlite3-shm",
    "secrets.json", "id_rsa", "id_ed25519", "id_dsa",
    ".netrc", ".pgpass",
})
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")


def _arg_targets_secret(args: list[str], config: dict | None) -> bool:
    if os.environ.get("JJKINGCODE_FS_NO_SANDBOX", "0") == "1":
        return False
    base = Path((config or {}).get("_worktree_cwd") or Path.cwd())
    candidates: list[str] = []
    for a in args:
        if not a or a == "--":
            continue
        if a.startswith("--") and "=" in a:
            candidates.append(a.split("=", 1)[1])
        elif not a.startswith("-"):
            candidates.append(a)
    for raw in candidates:
        lower = raw.lower().rstrip("/")
        basename = os.path.basename(lower)
        if basename in _SECRET_BASENAMES or basename.endswith(_SECRET_SUFFIXES):
            return True
        if basename == ".env" or (basename.startswith(".env.") and not basename.endswith(_SAFE_ENV_SUFFIXES)):
            return True
        if ".ssh/" in lower or "/.jjkingcode/" in lower or lower.startswith(".jjkingcode/"):
            return True
        try:
            p = Path(raw).expanduser()
            resolved = p.resolve() if p.is_absolute() else (base / p).resolve()
            if _is_secret_path(resolved):
                return True
        except Exception:
            continue
    return False


def _classify_segment(tokens: list[str], extra_safe: frozenset[str], config: dict | None = None) -> bool:
    """Return True if one pipeline segment is a known read-only invocation."""
    if not tokens or not tokens[0]:
        return False
    prog_raw = tokens[0]
    # A shell assignment or a local executable sharing a familiar basename
    # is not automatically covered by the read-only vocabulary.
    if '=' in prog_raw:
        return False
    prog = os.path.basename(prog_raw)
    args = tokens[1:]
    if prog in _SHELL_STATE_COMMANDS:
        return False
    if '/' in prog_raw and os.path.dirname(prog_raw) not in _SYSTEM_BIN_DIRS:
        return prog_raw in extra_safe

    if args and all(a in _INFO_ONLY_FLAGS for a in args):
        return prog in _READ_ONLY_COMMANDS or prog in _READ_ONLY_SUBCOMMANDS or prog in _NEVER_SAFE or prog in extra_safe
    if prog in _NEVER_SAFE and prog not in extra_safe:
        return False

    if prog == 'git' and any(a == '-c' or (a.startswith('-c') and not a.startswith('--'))
                             or a.startswith(('--config-env', '--exec-path', '--ext-diff', '--textconv', '--output'))
                             for a in args):
        return False

    if prog in _READ_ONLY_SUBCOMMANDS:
        # Skip global flags before the subcommand, including the ones that
        # take a value — `git -C /repo status` is still `git status`.
        sub, sub_idx, skip = "", -1, False
        for idx, a in enumerate(args):
            if skip:
                skip = False
                continue
            if a.startswith("-"):
                skip = a in _SUBCOMMAND_GLOBAL_VALUE_FLAGS and "=" not in a
                continue
            sub = a
            sub_idx = idx
            break
        if sub not in _READ_ONLY_SUBCOMMANDS[prog]:
            return False
        guard = _SUBCOMMAND_FLAG_GUARDS.get((prog, sub))
        if guard:
            return bool(guard(args[sub_idx + 1:]))
        return True

    if prog in _READ_ONLY_COMMANDS or prog in extra_safe:
        if prog in _FILE_ARG_COMMANDS and _arg_targets_secret(args, config):
            return False
        guard = _COMMAND_FLAG_GUARDS.get(prog)
        return bool(guard(args)) if guard else True

    return False


def _extra_readonly(config: dict | None) -> frozenset[str]:
    extra = (config or {}).get('bash_safe_extra')
    if not isinstance(extra, (list, set, tuple, frozenset)):
        return frozenset()
    return frozenset(name for name in extra if isinstance(name, str))


def _is_safe_bash(cmd: str, config: dict | None = None) -> bool:
    """True only if every parsed command is known read-only."""
    segments = _shell_segments(cmd)
    extra = _extra_readonly(config)
    return bool(segments) and all(_classify_segment(segment.words, extra, config) for segment in segments)


def _segment_grant(segment: _ShellSegment) -> str:
    program = segment.words[0]
    if not program or '=' in program or os.path.basename(program) in _NO_REMEMBER:
        return ''
    # Hash the literal segment, not the program basename or a normalized
    # argv approximation. No command arguments enter persisted grant values.
    return BASH_GRANT_PREFIX + hashlib.sha256(segment.source.encode('utf-8', 'surrogatepass')).hexdigest()


def bash_grant_signature(command: str) -> str:
    """Return a reusable key for one literal command, or no key."""
    segments = _shell_segments(command)
    return _segment_grant(segments[0]) if segments and len(segments) == 1 else ''


def bash_grants_cover(command: str, grants: set[str], config: dict) -> bool:
    """Check each segment independently. Old program-only keys are inert."""
    if not any(isinstance(key, str) and key.startswith(BASH_GRANT_PREFIX) for key in grants):
        return False
    segments = _shell_segments(command)
    extra = _extra_readonly(config)
    return bool(segments) and all(
        _classify_segment(segment.words, extra, config) or (key := _segment_grant(segment)) and key in grants
        for segment in segments
    )


# Path patterns that hold credentials or system secrets — never accessed by
# default, even when no allowed_root is configured. Set
# JJKINGCODE_FS_NO_SANDBOX=1 to bypass (e.g. when intentionally auditing
# your own secrets).
_SAFE_ENV_SUFFIXES = (".example", ".sample", ".template", ".dist", ".schema", ".default")
_SECRET_SSH_PUBLIC = frozenset({"config", "known_hosts", "known_hosts.old", "authorized_keys"})
_SECRET_CACHE: tuple[Path, tuple[Path, ...], frozenset[Path], Path] | None = None
_AGRI_DIR_CACHE: tuple[str | None, Path, Path] | None = None


def _resolved_secrets() -> tuple[tuple[Path, ...], frozenset[Path], Path]:
    global _SECRET_CACHE
    home = Path.home()
    if _SECRET_CACHE is not None and _SECRET_CACHE[0] == home:
        return _SECRET_CACHE[1], _SECRET_CACHE[2], _SECRET_CACHE[3]
    dirs = tuple(p.resolve(strict=False) for p in (
        home / '.jjkingcode' / 'project-trust',
        home / ".aws",
        home / ".gnupg",
        home / ".kube",
        home / ".docker",
        Path("/root"),
        Path("/etc/sudoers.d"),
    ))
    files = frozenset(p.resolve(strict=False) for p in (
        home / ".jjkingcode" / "web_secret",
        home / ".jjkingcode" / "web.db",
        home / ".netrc",
        home / ".pgpass",
        Path("/etc/shadow"),
        Path("/etc/gshadow"),
        Path("/etc/sudoers"),
    ))
    ssh_prefix = (home / ".ssh").resolve(strict=False)
    _SECRET_CACHE = (home, dirs, files, ssh_prefix)
    return dirs, files, ssh_prefix


def _is_secret_name(name_lower: str) -> bool:
    return name_lower == ".env" or (
        name_lower.startswith(".env.") and not name_lower.endswith(_SAFE_ENV_SUFFIXES)
    )


def _is_secret_path_with(
    resolved: Path,
    secret_dirs: tuple[Path, ...],
    secret_files: frozenset[Path],
    ssh_prefix: Path,
) -> bool:
    if _is_secret_name(resolved.name.lower()):
        return True
    if resolved in secret_files:
        return True
    if any(resolved.is_relative_to(d) for d in secret_dirs):
        return True
    # ~/.ssh: deny everything except the documented public files (config,
    # known_hosts, authorized_keys). Private keys (id_*) are always denied.
    if resolved.is_relative_to(ssh_prefix):
        rel = resolved.relative_to(ssh_prefix)
        return rel.name not in _SECRET_SSH_PUBLIC or rel.parent != Path(".")
    return False


def _is_secret_path(resolved: Path) -> bool:
    """Best-effort check: is this path a known credential / secret store?"""
    secret_dirs, secret_files, ssh_prefix = _resolved_secrets()
    return _is_secret_path_with(resolved, secret_dirs, secret_files, ssh_prefix)


def protected_agri_dir() -> Path:
    """Resolve the active agronomy production data directory (~/.jjkingcode/agri or JJKINGCODE_AGRI_DIR)."""
    global _AGRI_DIR_CACHE
    raw = os.environ.get("JJKINGCODE_AGRI_DIR")
    home = Path.home()
    if _AGRI_DIR_CACHE is not None and _AGRI_DIR_CACHE[0] == raw and _AGRI_DIR_CACHE[1] == home:
        return _AGRI_DIR_CACHE[2]
    target = Path(raw).expanduser() if raw else (home / ".jjkingcode" / "agri")
    resolved = target.resolve(strict=False)
    _AGRI_DIR_CACHE = (raw, home, resolved)
    return resolved


def is_inside_protected_agri_dir(path: str | Path, *, allow_attachments_read: bool = False) -> bool:
    """Return True if path resolves inside the protected agri production directory."""
    try:
        resolved = Path(path).expanduser().resolve(strict=False)
    except Exception:
        return True
    agri_root = protected_agri_dir()
    if resolved != agri_root and not resolved.is_relative_to(agri_root):
        return False
    if allow_attachments_read:
        rel = resolved.relative_to(agri_root)
        if rel.parts and rel.parts[0] == "attachments" and len(rel.parts) >= 2:
            return False
    return True


def _check_agri_dir_guard(resolved: Path, *, read_only: bool, agri_root: Path | None = None) -> str | None:
    root = agri_root if agri_root is not None else protected_agri_dir()
    if resolved == root or resolved.is_relative_to(root):
        if not read_only:
            return (
                "Error: direct write/edit access to the agri production directory "
                f"('{root}') is strictly forbidden. Use controlled Agri*/Parcel* tools."
            )
        rel = resolved.relative_to(root)
        first_part = rel.parts[0] if rel.parts else ""
        if (
            first_part == "backups"
            or ".sqlite3" in resolved.name.lower()
            or resolved == root
        ):
            return (
                "Error: direct file read of agri production databases or backups is forbidden. "
                "Use AgriRead or ParcelInspect instead."
            )
    return None


def _check_resolved_path(
    resolved: Path,
    display_path: str,
    config: dict | None,
    *,
    read_only: bool = True,
) -> str | None:
    cfg = config or {}
    agri_denied = _check_agri_dir_guard(resolved, read_only=read_only)
    if agri_denied:
        return agri_denied

    allowed_root = cfg.get("allowed_root") or cfg.get("_worktree_cwd")
    if allowed_root:
        roots = [allowed_root]
        if read_only:
            roots.extend(cfg.get("_readonly_roots") or [])
        try:
            if not any(resolved.is_relative_to(Path(root).resolve()) for root in roots):
                return "Error: path is outside the allowed root for this run (workspace and permitted read-only assets)."
        except (OSError, TypeError, ValueError) as e:
            return f"Error: path validation failed: {e}"

    if os.environ.get("JJKINGCODE_FS_NO_SANDBOX", "0") != "1":
        if _is_secret_path(resolved):
            return (
                f"Error: path '{display_path}' is on the credential denylist "
                f"(SSH keys, ~/.aws, ~/.gnupg, /etc/shadow, etc.). "
                f"Set JJKINGCODE_FS_NO_SANDBOX=1 to override."
            )
    return None


def check_path_access(file_path: str, config: dict | None, *, write: bool = False) -> tuple[Path | None, str | None]:
    """Resolve file_path relative to session worktree and enforce security/agri-dir guards."""
    cfg = config or {}
    try:
        base = Path(cfg.get("_worktree_cwd") or Path.cwd())
        resolved = (base / file_path).resolve(strict=False)
    except Exception as exc:
        return None, f"Error: path validation failed: {exc}"
    denied = _check_resolved_path(resolved, str(resolved), cfg, read_only=not write)
    if denied:
        return None, denied
    return resolved, None


def _check_path_allowed(file_path: str, config: dict, *, read_only: bool = True) -> str | None:
    """Return an error string if file_path is disallowed, else None.

    Two layers of defense:
      1. If config["allowed_root"] / config["_worktree_cwd"] is set, the
         file_path must resolve inside that root.
      2. Independent of (1), a default credential denylist refuses paths
         like ~/.ssh/id_*, ~/.aws/credentials, /etc/shadow, etc., and the
         agronomy production directory guard protects ~/.jjkingcode/agri.
    """
    try:
        base = Path((config or {}).get("_worktree_cwd") or Path.cwd())
        resolved = (base / file_path).resolve()
    except Exception as e:
        return f"Error: path validation failed: {e}"
    return _check_resolved_path(resolved, file_path, config, read_only=read_only)


class CompiledPathChecker:
    """Pre-resolved path authorization checker for bulk directory scans (Glob, GIS sidecars)."""

    __slots__ = (
        "base",
        "read_only",
        "agri_root",
        "allowed_roots",
        "roots_error",
        "no_sandbox",
        "secret_dirs",
        "secret_files",
        "ssh_prefix",
    )

    def __init__(self, config: dict | None, *, read_only: bool = True):
        cfg = config or {}
        self.base = Path(cfg.get("_worktree_cwd") or Path.cwd())
        self.read_only = read_only
        self.agri_root = protected_agri_dir()
        self.roots_error: str | None = None
        allowed_root = cfg.get("allowed_root") or cfg.get("_worktree_cwd")
        if allowed_root:
            raw_roots = [allowed_root]
            if read_only:
                raw_roots.extend(cfg.get("_readonly_roots") or [])
            try:
                self.allowed_roots: tuple[Path, ...] | None = tuple(Path(r).resolve() for r in raw_roots)
            except (OSError, TypeError, ValueError) as exc:
                self.allowed_roots = ()
                self.roots_error = f"Error: path validation failed: {exc}"
        else:
            self.allowed_roots = None
        self.no_sandbox = os.environ.get("JJKINGCODE_FS_NO_SANDBOX", "0") == "1"
        if self.no_sandbox:
            self.secret_dirs: tuple[Path, ...] = ()
            self.secret_files: frozenset[Path] = frozenset()
            self.ssh_prefix: Path | None = None
        else:
            self.secret_dirs, self.secret_files, self.ssh_prefix = _resolved_secrets()

    def check_resolved(self, resolved: Path, display_path: str = "") -> str | None:
        agri_denied = _check_agri_dir_guard(resolved, read_only=self.read_only, agri_root=self.agri_root)
        if agri_denied:
            return agri_denied
        if self.roots_error is not None:
            return self.roots_error
        if self.allowed_roots is not None:
            if not any(resolved.is_relative_to(r) for r in self.allowed_roots):
                return "Error: path is outside the allowed root for this run (workspace and permitted read-only assets)."
        if not self.no_sandbox and self.ssh_prefix is not None:
            if _is_secret_path_with(resolved, self.secret_dirs, self.secret_files, self.ssh_prefix):
                return (
                    f"Error: path '{display_path or resolved}' is on the credential denylist "
                    f"(SSH keys, ~/.aws, ~/.gnupg, /etc/shadow, etc.). "
                    f"Set JJKINGCODE_FS_NO_SANDBOX=1 to override."
                )
        return None

    def check_path(self, file_path: str | Path) -> str | None:
        try:
            resolved = (self.base / file_path).resolve()
        except Exception as e:
            return f"Error: path validation failed: {e}"
        return self.check_resolved(resolved, str(file_path))

    def dir_fully_denied(self, resolved_dir: Path) -> bool:
        """Return True when every non-symlink descendant inside resolved_dir is guaranteed denied."""
        if self.roots_error is not None:
            return True
        if self.allowed_roots is not None:
            if not any(resolved_dir.is_relative_to(r) or r.is_relative_to(resolved_dir) for r in self.allowed_roots):
                return True
        if resolved_dir == self.agri_root or resolved_dir.is_relative_to(self.agri_root):
            if not self.read_only:
                return True
            rel = resolved_dir.relative_to(self.agri_root)
            if rel.parts and rel.parts[0] == "backups":
                return True
        if not self.no_sandbox and self.ssh_prefix is not None:
            if any(resolved_dir.is_relative_to(d) for d in self.secret_dirs):
                return True
            # Subdirectories inside ~/.ssh are always denied; direct children may be public files.
            if resolved_dir != self.ssh_prefix and resolved_dir.is_relative_to(self.ssh_prefix):
                return True
        return False

    def dir_is_clean_root(self, resolved_dir: Path) -> bool:
        """Return True when non-symlink children cannot overlap agri/secret_dirs/ssh or escape allowed_roots."""
        if self.roots_error is not None:
            return False
        if self.allowed_roots is not None and not any(resolved_dir.is_relative_to(r) for r in self.allowed_roots):
            return False
        if resolved_dir == self.agri_root or resolved_dir.is_relative_to(self.agri_root) or self.agri_root.is_relative_to(resolved_dir):
            return False
        if not self.no_sandbox and self.ssh_prefix is not None:
            for d in (*self.secret_dirs, self.ssh_prefix):
                if resolved_dir == d or resolved_dir.is_relative_to(d) or d.is_relative_to(resolved_dir):
                    return False
            for f in self.secret_files:
                if f.is_relative_to(resolved_dir):
                    return False
        return True


def make_path_checker(config: dict | None, *, read_only: bool = True) -> CompiledPathChecker:
    return CompiledPathChecker(config, read_only=read_only)


def secret_search_excludes(root: Path) -> list[str]:
    # Both grep backends match basenames. Only exclude common names like
    # 'root' or 'shadow' when their protected paths are actually in scope.
    names = {'.[eE][nN][vV]', '.[eE][nN][vV].*'}
    if os.environ.get('JJKINGCODE_FS_NO_SANDBOX') != '1':
        dirs, files, ssh = _resolved_secrets()
        for path in (*dirs, *files, ssh):
            if path.name.startswith('.') or path.is_relative_to(root):
                names.add(path.name)
    return sorted(names)


FILE_PATH_FIELDS = {
    "Read": ("file_path", True), "Write": ("file_path", False),
    "Edit": ("file_path", False), "NotebookEdit": ("notebook_path", False),
    "SummarizeLargeFile": ("file_path", True),
    "Glob": ("path", True), "Grep": ("path", True),
    "GetDiagnostics": ("file_path", True),
}

DOMAIN_FILE_PATH_FIELDS = {
    "ParcelInspect": ("source_path", True),
    "ParcelImportPreview": ("source_path", True),
    "ParcelExport": ("output_dir", False),
}

_ALL_SCOPED_PATH_FIELDS = {**FILE_PATH_FIELDS, **DOMAIN_FILE_PATH_FIELDS}


def scoped_file_params(name: str, params: dict, config: dict) -> tuple[dict, str | None]:
    """Resolve built-in and domain file-tool paths without changing the process-wide cwd."""
    if name not in _ALL_SCOPED_PATH_FIELDS or not isinstance(params, dict):
        return params, None
    key, read_only = _ALL_SCOPED_PATH_FIELDS[name]
    value = params.get(key)
    if value is None or value == '':
        if name not in {'Glob', 'Grep'}:
            return params, None  # Preserve missing-parameter errors.
        value = '.'
    if not isinstance(value, (str, Path)):
        return params, 'Error: path must be a string.'
    try:
        base = Path((config or {}).get("_worktree_cwd") or Path.cwd())
        resolved_path = (base / value).resolve()
        resolved = str(resolved_path)
    except (OSError, ValueError) as exc:
        return params, f"Error: path validation failed: {exc}"
    denied = _check_resolved_path(resolved_path, resolved, config or {}, read_only=read_only)
    return {**params, key: resolved}, denied
