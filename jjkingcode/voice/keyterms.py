"""Project/user vocabulary hints, with opt-in coding context for STT."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

# ── Global agricultural keyterms ──────────────────────────────────────────
# High-frequency agricultural terms (Jiangsu, Zhejiang, Anhui, Shanghai rice/wheat production)
# Maintained fallback vocabulary; current farming terminology and mappings live
# in agri_structed/references/schema_and_mapping.md.

AGRI_KEYTERMS: list[str] = [
    # 肥料与养分
    "尿素", "复合肥", "二铵", "磷酸二铵", "氯化钾", "硫酸钾", "磷酸二氢钾",
    "底肥", "基肥", "追肥", "分蘖肥", "拔节肥", "穗肥", "叶面肥", "有机肥",
    # 农事作业与整地
    "泡田", "整地", "旋耕", "深翻", "打浆", "平整", "播种", "下种",
    "移栽", "插秧", "机插", "抛秧", "落谷", "育秧", "搁田", "晒田", "烤田",
    "排水", "灌水", "水层", "抽穗", "扬花", "灌浆", "收割", "机收", "脱粒",
    # 作物与生育期
    "水稻", "小麦", "出苗", "返青", "越冬", "分蘖", "拔节", "孕穗", "破口", "齐穗", "成熟",
    # 植保、病虫害与杂草
    "除草", "封闭除草", "稻瘟病", "纹枯病", "稻曲病", "赤霉病", "白粉病",
    "二化螟", "三化螟", "大螟", "稻纵卷叶螟", "稻飞虱", "蚜虫",
    "稗草", "千金子", "马唐", "鸭舌草", "三棱草",
    # 农药化学成分
    "吡蚜酮", "烯啶虫胺", "噻呋酰胺", "戊唑醇", "氰氟草酯", "五氟磺草胺",
    "氯虫苯甲酰胺", "甲维盐", "丙草胺", "丁草胺", "灭草松", "三环唑",
    # 度量衡与单位
    "亩", "斤", "公斤", "公分", "方水",
]

# ── Global coding keyterms ────────────────────────────────────────────────
# Terms that speech engines consistently mishear during coding dictation.
# Exclude anything trivially recognised (e.g. "file", "code") — only add
# terms where phonetic ambiguity is high.

GLOBAL_KEYTERMS: list[str] = [
    # Tools and protocols
    "MCP",
    "grep",
    "regex",
    "regex pattern",
    "ripgrep",
    "localhost",
    "codebase",
    "webhook",
    "OAuth",
    "gRPC",
    "JSON",
    "YAML",
    "dotfiles",
    "symlink",
    "subprocess",
    "subagent",
    "worktree",
    # Languages / runtimes
    "TypeScript",
    "JavaScript",
    "Python",
    "Rust",
    "Golang",
    "Dockerfile",
    "bash",
    # Common coding words with phonetic twins
    "pytest",
    "linter",
    "formatter",
    "middleware",
    "endpoint",
    "namespace",
    "async",
    "await",
    "refactor",
    "deprecate",
    "serialize",
    "deserialize",
    "Pydantic",
    "FastAPI",
    "SQLAlchemy",
]

MAX_KEYTERMS = 50


# ── Helpers ───────────────────────────────────────────────────────────────

def split_identifier(name: str) -> list[str]:
    """Split camelCase / PascalCase / kebab-case / snake_case into words.

    Fragments ≤ 2 chars or > 20 chars are discarded.

    Examples:
        "jjkingcode" → ["jjking", "code"]
        "MyWebhookHandler" → ["My", "Webhook", "Handler"]
    """
    # camelCase / PascalCase
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    parts = re.split(r"[-_./\s]+", spaced)
    return [p.strip() for p in parts if 3 <= len(p.strip()) <= 20]


def _git_branch() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=3,
        )
        branch = result.stdout.strip()
        return branch if branch and branch != "HEAD" else None
    except Exception:
        return None


def _project_root() -> Path | None:
    """Find the git root or fall back to cwd."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=3,
        )
        root = result.stdout.strip()
        if root:
            return Path(root)
    except Exception:
        pass
    return Path.cwd()


def _is_agri_project(root: Path | None = None) -> bool:
    """Detect whether current workspace or repository is an agricultural project."""
    target = root or _project_root() or Path.cwd()
    name = target.name.lower()
    if "agri" in name or "crop" in name or "farm" in name:
        return True
    return any((p / 'agri_structed').is_dir() for p in (target, target.parent))


def _recent_py_files(root: Path, limit: int = 20) -> list[Path]:
    """Return the most-recently modified Python/TS/JS files in the repo."""
    try:
        result = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            capture_output=True, text=True, timeout=5, cwd=str(root),
        )
        files = [
            root / f for f in result.stdout.splitlines()
            if f.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"))
        ]
        # Sort by mtime descending
        files.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        return files[:limit]
    except Exception:
        return []


# ── Public API ────────────────────────────────────────────────────────────

def _unique_keyterms(terms) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for term in terms:
        term = str(term).strip()
        if not term or term.startswith("#") or term in seen:
            continue
        seen.add(term)
        result.append(term)
        if len(result) >= MAX_KEYTERMS:
            break
    return result


def _configured_keyterms() -> list[str] | None:
    paths = (
        Path.cwd() / ".jjkingcode" / "voice_keyterms.txt",
        Path.cwd() / ".jjkingcode" / "agri_keyterms.txt",
        Path.home() / ".jjkingcode" / "voice_keyterms.txt",
        Path.home() / ".jjkingcode" / "agri_keyterms.txt",
    )
    for path in paths:
        if not path.is_file():
            continue
        try:
            return _unique_keyterms(path.read_text(encoding="utf-8-sig").splitlines())
        except (OSError, UnicodeError) as exc:
            from jjkingcode.common import logging_utils
            logging_utils.warn("voice_keyterms_read_failed", path=str(path), error=str(exc))
            return []
    return None


def get_voice_keyterms(
    recent_files: list[str] | None = None,
    *,
    config: dict | None = None,
    domain: str | None = None,
) -> list[str]:
    """Read project/user vocabulary hints flexibly.

    Priority & Domain selection:
      1. Explicit config['voice_keyterms'] (list of custom words).
      2. File-based vocabulary (.jjkingcode/voice_keyterms.txt or agri_keyterms.txt).
      3. Domain configuration:
         - domain='agri' / config['voice_domain'] == 'agri' / config['voice_agri_keyterms'] is True
           -> provides AGRI_KEYTERMS
         - domain='coding' / config['voice_domain'] == 'coding' / config['voice_coding_keyterms'] is True
           -> provides GLOBAL_KEYTERMS + identifiers
         - domain='all' / config['voice_domain'] == 'all'
           -> combines both AGRI_KEYTERMS and GLOBAL_KEYTERMS
         - Default: agriculture keyterms unless voice_agri_keyterms is explicitly False.
           This does not detect the workspace or enable a transcription provider.
    """
    cfg = config or {}
    if cfg.get("voice_keyterms"):
        return _unique_keyterms(cfg["voice_keyterms"])

    configured = _configured_keyterms()
    if configured is not None:
        return configured

    active_domain = domain or cfg.get("voice_domain")
    use_agri = False
    use_coding = False

    if active_domain == "agri" or cfg.get("voice_agri_keyterms") is True:
        use_agri = True
    elif active_domain == "coding" or cfg.get("voice_coding_keyterms") is True:
        use_coding = True
    elif active_domain == "all":
        use_agri = True
        use_coding = True
    else:
        # Default for Agronomy & GIS specialized agent: agriculture keyterms are enabled by default
        if cfg.get("voice_agri_keyterms") is not False:
            use_agri = True
        if cfg.get("voice_coding_keyterms") is True:
            use_coding = True

    terms: list[str] = []
    if use_agri:
        terms.extend(AGRI_KEYTERMS)

    if use_coding:
        terms.extend(GLOBAL_KEYTERMS)
        root = _project_root()
        if root and root.name:
            name = root.name
            if 2 < len(name) <= 50:
                terms.append(name)
            terms.extend(split_identifier(name))
        branch = _git_branch()
        if branch:
            terms.extend(split_identifier(branch))
        files = [Path(path) for path in (recent_files or [])] + _recent_py_files(root or Path.cwd())
        for path in files:
            if len(terms) >= MAX_KEYTERMS:
                break
            if path.stem:
                terms.extend(split_identifier(path.stem))

    return _unique_keyterms(terms)
