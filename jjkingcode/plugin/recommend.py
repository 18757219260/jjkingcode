"""Plugin recommendation engine: match installed + marketplace plugins to context."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .store import list_plugins


# ── Marketplace ───────────────────────────────────────────────────────────────

BUILTIN_MARKETPLACE: list[dict] = [
    # ── Agricultural & Scientific Agent Tools ───────────────────────────
    {
        "name": "crop-model-sim",
        "description": "WOFOST / PCSE 作物生长模拟与参数率定（示例索引）",
        "tags": ["crop", "wofost", "pcse", "simulation", "agriculture", "yield", "growth", "水稻", "作物", "模型", "模拟", "农学", "产量"],
        "source": "",
    },
    {
        "name": "remote-sensing-spatial",
        "description": "GeoTIFF、NDVI 栅格计算与农田矢量分析（示例索引）",
        "tags": ["remote-sensing", "raster", "gis", "geotiff", "ndvi", "shapefile", "satellite", "遥感", "栅格", "矢量", "地块", "卫星", "地图"],
        "source": "",
    },
    {
        "name": "agri-survey-speech",
        "description": "口语化农事记录抽取与田间调研语音转写（示例索引）",
        "tags": ["speech", "audio", "farmer", "dialect", "survey", "oral", "field-survey", "语音", "方言", "调研", "农事", "录音"],
        "source": "",
    },
    # ── General Developer Tools ─────────────────────────────────────────
    {
        "name": "git-tools",
        "description": "Git 辅助工具：日志图谱、blame 与 bisect（示例索引）",
        "tags": ["git", "vcs", "version control", "diff", "blame", "版本控制"],
        "source": "",
    },
    {
        "name": "python-linter",
        "description": "对 Python 代码运行 ruff / mypy / black 检查（示例索引）",
        "tags": ["python", "lint", "format", "type check", "mypy", "ruff", "black", "代码检查"],
        "source": "",
    },
    {
        "name": "web-scraper",
        "description": "支持 JS 渲染的网页抓取与解析工具（示例索引）",
        "tags": ["web", "scrape", "html", "browser", "playwright", "selenium", "爬虫", "网页"],
        "source": "",
    },
    {
        "name": "sql-tools",
        "description": "查询与检查 SQLite / Postgres / MySQL 数据库（示例索引）",
        "tags": ["sql", "database", "db", "sqlite", "postgres", "mysql", "query", "数据库", "查询"],
        "source": "",
    },
    {
        "name": "test-runner",
        "description": "运行 pytest / unittest 并解析测试结果（示例索引）",
        "tags": ["test", "pytest", "unittest", "coverage", "tdd", "测试", "单元测试"],
        "source": "",
    },
    {
        "name": "diagram-tools",
        "description": "生成 Mermaid / PlantUML 流程图与架构图（示例索引）",
        "tags": ["diagram", "mermaid", "plantuml", "uml", "flowchart", "architecture", "图表", "流程图", "架构图"],
        "source": "",
    },
    {
        "name": "aws-tools",
        "description": "AWS CLI 封装（S3、EC2、Lambda、CloudWatch）（示例索引）",
        "tags": ["aws", "cloud", "s3", "ec2", "lambda", "cloudwatch", "iam", "云服务"],
        "source": "",
    },
]

_CUSTOM_MARKETPLACE: list[dict] = []


def register_marketplace_entry(entry: dict) -> None:
    """Dynamically register a marketplace entry at runtime."""
    _CUSTOM_MARKETPLACE.append(entry)


def clear_custom_marketplace() -> None:
    """Clear dynamically registered marketplace entries (for tests/reset)."""
    _CUSTOM_MARKETPLACE.clear()


def get_marketplace() -> list[dict]:
    """Return active marketplace entries from custom config, environment, or builtins."""
    entries: list[dict] = []
    if _CUSTOM_MARKETPLACE:
        entries.extend(_CUSTOM_MARKETPLACE)

    # Check local config file: .jjkingcode/marketplace.json or ~/.jjkingcode/marketplace.json
    for path in (Path.cwd() / ".jjkingcode" / "marketplace.json", Path.home() / ".jjkingcode" / "marketplace.json"):
        if path.is_file():
            try:
                import json
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    entries.extend(data)
                elif isinstance(data, dict) and "plugins" in data:
                    entries.extend(data["plugins"])
                break
            except Exception:
                pass

    seen = {e["name"] for e in entries if "name" in e}
    for e in BUILTIN_MARKETPLACE:
        if e.get("name") not in seen:
            entries.append(e)

    return entries


@dataclass
class PluginRecommendation:
    name: str
    description: str
    source: str
    score: float
    reasons: list[str]
    installed: bool = False
    enabled: bool = False


def _tokenize(text: str) -> set[str]:
    """Lower-case word tokens (ASCII words + CJK segments) from text."""
    lowered = text.lower()
    tokens = set(re.findall(r"[a-z0-9_\-]+", lowered))
    for seg in re.findall(r"[\u4e00-\u9fff]+", lowered):
        tokens.add(seg)
        if len(seg) >= 2:
            for i in range(len(seg) - 1):
                tokens.add(seg[i : i + 2])
    return tokens


def has_custom_marketplace() -> bool:
    """Return True if a custom runtime or local marketplace.json file is configured."""
    if _CUSTOM_MARKETPLACE:
        return True
    return any(
        path.is_file()
        for path in (Path.cwd() / ".jjkingcode" / "marketplace.json", Path.home() / ".jjkingcode" / "marketplace.json")
    )


def _score_against_context(
    entry: dict,
    context_tokens: set[str],
) -> tuple[float, list[str]]:
    """Return (score, reasons) for a marketplace entry vs context tokens."""
    score = 0.0
    reasons: list[str] = []

    name_tokens = _tokenize(entry.get("name", ""))
    desc_tokens = _tokenize(entry.get("description", ""))
    tag_tokens: set[str] = set()
    for tag in entry.get("tags", []):
        tag_tokens.update(_tokenize(tag))

    # Tag match: highest weight
    tag_hits = tag_tokens & context_tokens
    if tag_hits:
        score += len(tag_hits) * 3.0
        reasons.append(f"tags match: {', '.join(sorted(tag_hits))}")

    # Name match
    name_hits = name_tokens & context_tokens
    if name_hits:
        score += len(name_hits) * 2.0
        reasons.append(f"name match: {', '.join(sorted(name_hits))}")

    # Description match
    desc_hits = desc_tokens & context_tokens - {"the", "a", "an", "and", "or", "of", "to", "in", "for", "with"}
    if desc_hits:
        score += len(desc_hits) * 0.5

    return score, reasons


def recommend_plugins(
    context: str = "",
    top_n: int = 5,
    include_installed: bool = False,
    cross_pollinate: bool = False,
) -> list[PluginRecommendation]:
    """
    Given a natural-language context string (e.g. current task description or
    user message), return up to top_n plugin recommendations sorted by relevance.

    Args:
        context: Free-text description of the current task / need. If empty,
                 context is synthesized from installed plugins and project files.
        top_n: Maximum number of recommendations.
        include_installed: If True, include already-installed plugins in results.
        cross_pollinate: If True, also incorporate tags from installed plugins.
    """
    context_tokens = _tokenize(context) if context else set()

    # If no explicit query, discover context flexibly from installed plugin tags
    if not context_tokens or cross_pollinate:
        installed_for_context = list_plugins()
        for entry in installed_for_context:
            if entry.manifest:
                for tag in entry.manifest.tags:
                    context_tokens.update(_tokenize(tag))

    if not context_tokens:
        return []

    # Build installed set
    installed_entries = list_plugins()
    installed_names = {e.name for e in installed_entries}
    installed_enabled = {e.name for e in installed_entries if e.enabled}

    results: list[PluginRecommendation] = []

    for mp_entry in get_marketplace():
        name = mp_entry["name"]
        is_installed = name in installed_names
        is_enabled = name in installed_enabled

        if is_installed and not include_installed:
            continue

        score, reasons = _score_against_context(mp_entry, context_tokens)
        if score > 0:
            results.append(PluginRecommendation(
                name=name,
                description=mp_entry.get("description", ""),
                source=mp_entry.get("source", ""),
                score=score,
                reasons=reasons,
                installed=is_installed,
                enabled=is_enabled,
            ))

    results.sort(key=lambda r: r.score, reverse=True)
    return results[:top_n]


def recommend_from_files(
    paths: list[Path],
    top_n: int = 5,
) -> list[PluginRecommendation]:
    """Recommend plugins based on the types of files in the current project."""
    context_parts: list[str] = []
    ext_map = {
        ".py": "python",
        ".ts": "typescript javascript",
        ".tsx": "typescript react javascript",
        ".js": "javascript",
        ".rs": "rust",
        ".go": "golang",
        ".java": "java",
        ".sql": "sql database",
        ".yaml": "yaml config",
        ".yml": "yaml config",
        ".tf": "terraform aws cloud",
        ".md": "markdown docs",
    }
    for p in paths:
        label = ext_map.get(p.suffix.lower(), "")
        if label:
            context_parts.append(label)

    return recommend_plugins(" ".join(context_parts), top_n=top_n)


def format_recommendations(recs: list[PluginRecommendation]) -> str:
    if not recs:
        return "No plugin recommendations for the current context."
    lines = ["Plugin recommendations:"]
    for i, rec in enumerate(recs, 1):
        status = " [installed]" if rec.installed else ""
        lines.append(f"  {i}. {rec.name}{status} — {rec.description}")
        if rec.reasons:
            lines.append(f"     Reason: {'; '.join(rec.reasons)}")
        if rec.source:
            lines.append(f"     Install: /plugin install {rec.name}@{rec.source}")
        else:
            lines.append(f"     Install: /plugin install {rec.name}@<git_url_or_path>")
    return "\n".join(lines)
