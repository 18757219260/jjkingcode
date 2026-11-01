"""Browser checks for retired PTY routes, not an interactive terminal."""
from __future__ import annotations

from playwright.sync_api import expect

from browser_modern_acceptance import new_conversation, request


def terminal_checks(page, output, _home, checks):
    new_conversation(page)
    assert page.get_by_role("link", name="打开独立终端", exact=True).count() == 0
    assert page.locator(".xterm").count() == 0
    checks.append("retired_terminal_navigation_and_xterm_absent")
    page.locator("#prompt-input").fill("/help")
    page.locator("#send-btn").click()
    reply = page.locator(".msg.assistant").last
    expect(reply).to_contain_text("JjKingCode — Web commands")
    for command in ("/help", "/config", "/skills"):
        expect(reply).to_contain_text(command)
    checks.append("web_slash_help_retained_without_pty")
    for path in ("/terminal", "/xterm.min.js", "/xterm.min.css", "/addon-fit.min.js", "/addon-web-links.min.js"):
        assert request(page, path, allow_error=True)["status"] == 404, path
    checks.append("retired_terminal_page_and_static_assets_404")
    for path in ("/api/auth", "/api/session", "/api/input", "/api/resize"):
        assert request(page, path, method="POST", body={}, allow_error=True)["status"] == 404, path
    assert request(page, "/api/stream?sid=obsolete", allow_error=True)["status"] == 404
    checks.append("retired_terminal_auth_and_pty_http_endpoints_404")
    outcome = page.evaluate("""() => new Promise((resolve) => {
      let opened = false;
      const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/ws/terminal`);
      const timer = setTimeout(() => { socket.close(); resolve({opened, timedOut:true}); }, 5000);
      socket.onopen = () => { opened = true; socket.close(); };
      socket.onerror = () => {};
      socket.onclose = () => { clearTimeout(timer); resolve({opened, timedOut:false}); };
    })""")
    assert outcome == {"opened": False, "timedOut": False}
    checks.append("retired_terminal_websocket_never_opens")
    page.screenshot(path=str(output / "retired-terminal-boundaries.png"), full_page=True)
