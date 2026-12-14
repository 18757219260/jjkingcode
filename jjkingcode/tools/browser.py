"""Lightweight browser tool — render JS pages, extract content, take screenshots.

Requires: pip install jjkingcode[browser]  (installs playwright)
Falls back gracefully when not installed.
"""
from __future__ import annotations

from jjkingcode.tools.registry import ToolDef, register_tool

_INSTALL_HINT = (
    "Browser tool requires playwright. Install with:\n"
    "  pip install playwright && playwright install chromium\n"
    "Or: pip install jjkingcode[browser]"
)


def _web_browse(params: dict, config: dict) -> str:
    """Browse a URL with a headless browser, rendering JavaScript."""
    from urllib.parse import urlparse
    from jjkingcode.tools.security import _check_path_allowed
    from jjkingcode.tools.web import validate_public_url

    url = params.get("url", "")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        return f"Error: only http:// and https:// URLs are supported (got '{url}')."
    ssrf_err = validate_public_url(url)
    if ssrf_err:
        return ssrf_err

    action = params.get("action", "extract")
    explicit_save_path = (params.get("path") or params.get("file_path")) if action == "screenshot" else None
    if explicit_save_path:
        denied = _check_path_allowed(explicit_save_path, config, read_only=False)
        if denied:
            return denied

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return _INSTALL_HINT
    selector = params.get("selector")
    raw_wait = params.get("wait", 3)
    if isinstance(raw_wait, bool):
        return "Error: 'wait' must be a finite number between 0 and 30."
    try:
        import math
        wait_seconds = float(raw_wait)
    except (TypeError, ValueError):
        return "Error: 'wait' must be a finite number between 0 and 30."
    if not math.isfinite(wait_seconds):
        return "Error: 'wait' must be a finite number between 0 and 30."
    wait_seconds = max(0.0, min(wait_seconds, 30.0))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_default_timeout(30000)
                page.goto(url, wait_until="networkidle", timeout=30000)
                landed_url = getattr(page, "url", None)
                if isinstance(landed_url, str) and landed_url:
                    ssrf_after = validate_public_url(landed_url)
                    if ssrf_after:
                        return ssrf_after

                if wait_seconds > 0:
                    page.wait_for_timeout(int(wait_seconds * 1000))

                if action == "screenshot":
                    import base64
                    import time
                    from pathlib import Path
                    from jjkingcode.core import runtime
                    from jjkingcode.common.config import CONFIG_DIR
                    from jjkingcode.tools.registry import ToolOutcome, _pending_images_lock
                    screenshot = page.screenshot(full_page=False)
                    b64 = base64.b64encode(screenshot).decode()
                    # Save screenshot to disk with path scoping guard before creating directories
                    save_path = params.get("path") or params.get("file_path")
                    if not save_path:
                        worktree = (config or {}).get("_worktree_cwd")
                        save_dir = (Path(worktree) if worktree else CONFIG_DIR) / "screenshots"
                        save_path = str(save_dir / f"screenshot_{int(time.time())}.png")
                    denied = _check_path_allowed(save_path, config, read_only=False)
                    if denied:
                        return denied
                    Path(save_path).parent.mkdir(parents=True, exist_ok=True)
                    Path(save_path).write_bytes(screenshot)
                    # Attach image to session context for multimodal model inspection
                    ctx = runtime.get_ctx(config)
                    with _pending_images_lock:
                        if hasattr(ctx, "pending_images") and isinstance(ctx.pending_images, list):
                            ctx.pending_images.append(b64)
                        ctx.pending_image = b64
                    return ToolOutcome(
                        f"Screenshot captured ({len(screenshot)} bytes).\n"
                        f"Saved to: {save_path}\n"
                        "Image has been attached to the session context for multimodal inspection.",
                        meta={"_attached_images": [b64]},
                    )

                elif action == "click":
                    if not selector:
                        return "Error: 'selector' is required for click action."
                    page.click(selector)
                    page.wait_for_timeout(2000)
                    content = page.content()
                    return _html_to_text(content)

                else:  # extract (default)
                    if selector:
                        elements = page.query_selector_all(selector)
                        texts = []
                        for el in elements[:50]:
                            t = el.inner_text()
                            if t.strip():
                                texts.append(t.strip())
                        if not texts:
                            return f"No elements found matching selector: {selector}"
                        return f"Found {len(texts)} element(s):\n\n" + "\n---\n".join(texts)
                    else:
                        return page.inner_text("body")
            finally:
                browser.close()

    except Exception as e:
        return f"Browser error: {type(e).__name__}: {e}"


def _html_to_text(html: str) -> str:
    """Extract readable text from HTML using Web's robust HTML parser."""
    from jjkingcode.tools.web import _HTMLTextExtractor
    extractor = _HTMLTextExtractor(char_cap=50_000)
    extractor.feed(html)
    extractor.close()
    return extractor.get_text()


# ── Register ─────────────────────────────────────────────────────────────

register_tool(ToolDef(
    name="WebBrowse",
    schema={
        "name": "WebBrowse",
        "description": (
            "Browse a URL with a headless browser that renders JavaScript. "
            "Use this instead of WebFetch for dynamic/SPA pages that require JS rendering. "
            "Actions: 'extract' (get text content), 'screenshot' (capture page image), "
            "'click' (click an element then extract). "
            "Optionally filter content with a CSS selector."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The URL to browse",
                },
                "action": {
                    "type": "string",
                    "enum": ["extract", "screenshot", "click"],
                    "description": "Action to perform (default: extract)",
                },
                "selector": {
                    "type": "string",
                    "description": "Optional CSS selector to target specific elements",
                },
                "wait": {
                    "type": "number",
                    "description": "Seconds to wait after page load for JS to render (default: 3, max: 30)",
                },
            },
            "required": ["url"],
        },
    },
    func=_web_browse,
    read_only=False,
    concurrent_safe=True,
    cacheable=False,
))
