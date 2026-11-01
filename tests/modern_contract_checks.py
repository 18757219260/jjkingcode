"""Black-box message/privacy/Markdown parity for the production React workbench."""
from __future__ import annotations

import io
import json
import wave
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect

from browser_modern_acceptance import new_conversation, open_record_guide, request, select_tab, wait_run

FACT = "PRIVATE_ATTACHMENT_START\n" + "田间原始事实，不应进入聊天气泡。" * 1400 + "\nPRIVATE_ATTACHMENT_END"
LITERALS = ["<class 'int'>", "List<String>", '<root attr="x">v</root>', "&lt;literal&gt;"]
RAW = "<class 'int'> List<String> <root>value</root>"
NORMAL = '# 标题\n\n**强调**\n\n- 条目\n\n|列|值|\n|---|---|\n|A|1|\n\n[安全](https://example.com)'
ATTACK = '<script>window.__xss=1</script>\n<img src="https://invalid.example/x" onerror="window.__xss=1">\n<iframe src="https://invalid.example/"></iframe>\n<svg onload="window.__xss=1"></svg>\n<style>body{display:none}</style>\n[bad](javascript:alert(1))\n[data](data:text/html,x)\n[obfuscated](java&#x73;cript:alert(1))\n<a href="javascript:alert(1)" onclick="window.__xss=1">x</a>\n![remote](https://invalid.example/image.png)'
MARKDOWN = '\n\n'.join('`' + text + '`\n\n```text\n' + text + '\n```' for text in LITERALS)
MARKDOWN += '\n\n' + RAW + '\n\n' + NORMAL + '\n\n' + ATTACK


def long_attachment_bytes():
    """Synthetic silence; FACT is entered through the visible manual-review UI."""
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b'\x00\x00' * 1600)
    return output.getvalue()


def contract_checks(page, output: Path, checks, restart, frames):
    sid = new_conversation(page)
    select_tab(page, '技能')
    page.locator('[data-skill-name="contract-helper"]').get_by_role('button', name='本次使用', exact=True).click()
    prompt = page.locator('#prompt-input')
    prompt.fill('保留现有草稿')
    placeholder = prompt.get_attribute('placeholder')
    open_record_guide(page)
    guide = page.locator('#agri-record-guide')
    expect(guide).to_be_visible()
    assert '明确确认' in guide.inner_text() and '恢复自动调度' in guide.inner_text()
    assert prompt.input_value() == '保留现有草稿'
    assert prompt.get_attribute('placeholder') == placeholder
    expect(prompt).to_be_focused()
    assert 'contract-helper' in page.locator('#active-skill').inner_text()
    page.screenshot(path=str(output / '01-desktop-guide.png'), full_page=True)
    page.locator('#agri-record-guide-close').click()
    expect(guide).to_be_hidden()
    checks.append('desktop_guide_preserves_input_placeholder_skill')

    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='会话', exact=True).click()
    open_record_guide(page)
    expect(guide).to_be_visible()
    assert prompt.is_visible() and prompt.input_value() == '保留现有草稿'
    expect(prompt).to_be_focused()
    page.screenshot(path=str(output / '02-mobile-guide.png'), full_page=True)
    checks.append('mobile_guide_closes_sidebar')
    prompt.fill('')
    page.locator('#send-btn').click()
    wait_run(page, sid)
    expect(guide).to_be_hidden()
    expect(page.locator('.msg.user .bubble').last).to_have_text('请使用 contract-helper。')
    assert [frame for frame in frames if frame.get('type') == 'prompt'][-1]['prompt'] == ''
    expect(page.locator('#active-skill')).to_be_hidden()
    checks.append('empty_skill_raw_prompt_and_acceptance_cleanup')
    page.set_viewport_size({'width': 1440, 'height': 1000})
    expect(page.get_by_role('navigation', name='工作台导航', include_hidden=True)).to_have_count(0)

    expect(page.locator('#send-btn')).to_have_attribute('aria-label', '发送')
    expect(page.locator('#media-file-input')).to_have_count(1)
    page.evaluate('''() => {
        window.__contractUploadEvents = [];
        window.__contractUploadListener = event => {
            if (event.target.id === 'media-file-input') window.__contractUploadEvents.push({
                type: event.type, trusted: event.isTrusted, connected: event.target.isConnected,
                files: event.target.files?.length ?? 0
            });
        };
        document.addEventListener('change', window.__contractUploadListener, true);
    }''')
    card = page.locator('.media-attachment').filter(has_text='长附件.wav')
    try:
        with page.expect_response(lambda response: response.request.method == 'POST'
                                  and urlparse(response.url).path.startswith('/api/uploads/')
                                  and urlparse(response.url).path.endswith('/finalize')) as uploaded:
            with page.expect_file_chooser() as chooser:
                page.locator('#media-file-btn').click()
            chooser.value.set_files({'name': '长附件.wav',
                                     'mimeType': 'audio/wav',
                                     'buffer': long_attachment_bytes()})
        assert uploaded.value.status == 200
        completed = uploaded.value.json()
        assert completed['intent']['status'] == 'completed' and completed['intent']['kind'] == 'media', {
            key: completed['intent'][key] for key in ('status', 'kind', 'filename', 'session_id')
        }
        assert completed['intent']['session_id'] == sid
        attachment = completed['attachment']
        assert attachment['id'] == completed['intent']['asset_id'] and attachment['session_id'] == sid
        assert attachment['filename'] == '长附件.wav' and attachment['content_type'] == 'audio/wav'
        assert attachment['status'] == 'uploaded_pending' and not attachment['text']
        page.locator('summary').filter(has_text='附件校对与引用').click()
        expect(card).to_be_visible()
        expect(card.get_by_role('button', name='引用到聊天', exact=True)).to_be_disabled()
        card.get_by_role('button', name='手工记录或校对转写', exact=True).click()
        card.get_by_label('长附件.wav校对文本', exact=True).fill(FACT)
        with page.expect_response(lambda response: response.request.method == 'POST'
                                  and urlparse(response.url).path == f"/api/attachments/{attachment['id']}/transcript") as saved:
            card.get_by_role('button', name='保存校对文本', exact=True).click()
        assert saved.value.status == 200
        reviewed = saved.value.json()['attachment']
        assert reviewed['id'] == attachment['id'] and reviewed['session_id'] == sid
        assert reviewed['status'] == 'transcript_reviewed' and reviewed['text'] == FACT
        expect(card.get_by_role('button', name='取消引用', exact=True)).to_have_attribute('aria-pressed', 'true')
        page.set_viewport_size({'width': 390, 'height': 844})
        page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='对话', exact=True).click()
        if not card.is_visible():
            page.locator('summary').filter(has_text='附件校对与引用').click()
        expect(card).to_be_visible()
        card.get_by_role('button', name='取消引用', exact=True).scroll_into_view_if_needed()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        page.screenshot(path=str(output / '02a-media-review-mobile.png'), full_page=True)
        page.set_viewport_size({'width': 1440, 'height': 1000})
        expect(page.get_by_role('navigation', name='工作台导航', include_hidden=True)).to_have_count(0)
        if not card.is_visible():
            page.locator('summary').filter(has_text='附件校对与引用').click()
        card.get_by_role('button', name='取消引用', exact=True).click()
        card.get_by_role('button', name='引用到聊天', exact=True).click()
        expect(card.get_by_role('button', name='取消引用', exact=True)).to_have_attribute('aria-pressed', 'true')
        expect(page.locator('[data-media-attachment]').filter(has_text='长附件.wav')).to_be_visible()
        checks.append('manual_media_review_mobile_and_explicit_reference')
    finally:
        diagnostics = page.evaluate('''() => {
            document.removeEventListener('change', window.__contractUploadListener, true);
            return {events: window.__contractUploadEvents,
                inputs: [...document.querySelectorAll('#media-file-input')].map(input => ({
                    connected: input.isConnected, disabled: input.disabled, files: input.files.length
                })), queue: [...document.querySelectorAll('[data-upload-id]')].map(item => ({
                    id: item.dataset.uploadId, phase: item.dataset.uploadPhase
                }))};
        }''')
        (output / 'upload-diagnostics.json').write_text(json.dumps(diagnostics), encoding='utf-8')
    before = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    page.locator('#send-btn').click()
    wait_run(page, sid, excluding=before)
    page.locator('#messages').get_by_text('附件事实已接收，待核对。', exact=False).wait_for()
    expected = '请整理所选附件内容。\n\n附件：长附件.wav'
    expect(page.locator('.msg.user .bubble').last).to_have_text(expected)
    assert [frame for frame in frames if frame.get('type') == 'prompt'][-1]['prompt'] == ''
    payload = request(page, f'/api/sessions/{sid}')['data']
    assert payload['messages'][-2]['content'] == expected
    assert 'PRIVATE_ATTACHMENT_START' not in json.dumps(payload) and 'model_content' not in json.dumps(payload)
    exported = request(page, f'/api/sessions/{sid}/export')['data']
    assert 'PRIVATE_ATTACHMENT_START' not in str(exported)
    page.reload(wait_until='domcontentloaded')
    page.locator(f'[data-session-id="{sid}"]').click()
    expect(page.locator(f'[data-session-id="{sid}"]')).to_have_attribute('aria-current', 'page')
    expect(page.locator('.msg.user .bubble').last).to_have_text(expected)
    page.screenshot(path=str(output / '03-compact-history.png'), full_page=True)
    checks.append('long_attachment_ws_raw_prompt_compact_history_refresh_export')

    restart()
    page.reload(wait_until='domcontentloaded')
    page.locator(f'[data-session-id="{sid}"]').click()
    expect(page.locator(f'[data-session-id="{sid}"]')).to_have_attribute('aria-current', 'page')
    prompt.fill('重载后检查历史')
    page.locator('#send-btn').click()
    page.locator('#messages').get_by_text('历史事实完整', exact=False).wait_for()
    checks.append('server_restart_model_context_survives')

    # Block this tab's transport, not its store. All fallback state remains real.
    page.evaluate("""() => {
      const NativeWebSocket = window.WebSocket;
      window.__contractSockets = [];
      window.__contractWebSocket = NativeWebSocket;
      window.__contractBlockSockets = false;
      window.WebSocket = class extends NativeWebSocket {
        constructor(url, protocols) {
          super(window.__contractBlockSockets ? url.replace(/\/ws$/, '/offline-contract-ws') : url, protocols);
          window.__contractSockets.push(this);
        }
      };
    }""")
    # A navigation creates a new owned socket which the test can disconnect.
    other = new_conversation(page)
    page.locator(f'[data-session-id="{sid}"]').click()
    expect(page.locator(f'[data-session-id="{sid}"]')).to_have_attribute('aria-current', 'page')
    page.wait_for_function('window.__contractSockets.some(socket => socket.readyState === 1)')
    page.evaluate('window.__contractBlockSockets = true; window.__contractSockets.forEach(socket => socket.close())')
    page.route('**/api/sessions/*/snapshot?*', lambda route: route.continue_())
    fallback = []
    def capture(route):
        fallback.append(route.request.post_data_json)
        route.continue_()
    page.route('**/api/prompt', capture)
    open_record_guide(page)
    expect(guide).to_be_visible()
    fallback_before = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    prompt.fill('备用连接原文')
    with page.expect_request(lambda req: req.method == 'POST' and urlparse(req.url).path == '/api/prompt') as sent:
        page.locator('#send-btn').click()
    assert sent.value.post_data_json['prompt'] == '备用连接原文'
    wait_run(page, sid, excluding=fallback_before)
    expect(page.locator('#send-btn')).to_have_attribute('aria-label', '发送')
    expect(page.locator('.msg.user .bubble').last).to_have_text('备用连接原文')
    expect(page.locator('.msg.assistant .bubble').last).to_have_text('本轮已收到。')
    expect(guide).to_be_hidden()
    checks.append('http_fallback_raw_prompt_and_guide_cleanup')
    page.unroute('**/api/prompt', capture)

    # Reconnect may already have completed; close all newly-owned sockets again.
    page.evaluate('window.__contractBlockSockets = true; window.__contractSockets.forEach(socket => socket.close())')
    rejected = []
    def reject(route):
        rejected.append(route.request.post_data_json)
        route.fulfill(status=400, content_type='application/json', body='{"error":"离线验收模拟拒绝"}')
    page.route('**/api/prompt', reject)
    open_record_guide(page)
    draft = '  保留失败原文  '
    prompt.fill(draft)
    page.locator('#send-btn').click()
    page.locator('#messages').get_by_text('离线验收模拟拒绝', exact=False).last.wait_for()
    assert len(rejected) == 1 and rejected[0]['prompt'] == draft
    assert prompt.input_value() == draft
    expect(page.locator('.activity-indicator')).to_have_count(0)
    expect(guide).to_be_visible()
    page.unroute('**/api/prompt', reject)
    checks.append('failed_send_restores_raw_draft_not_default')

    # Navigate away from the rejected outbox before exercising actual rendering.
    page.evaluate('() => { window.WebSocket = window.__contractWebSocket; }')
    page.locator(f'[data-session-id="{other}"]').click()
    expect(page.locator(f'[data-session-id="{other}"]')).to_have_attribute('aria-current', 'page')
    page.evaluate("""() => {
      window.__contractMarkdownViolations = [];
      window.__contractObserver = new MutationObserver(() => {
        for (const node of document.querySelectorAll('.markdown-content')) {
          if (node.querySelector('script,img,iframe,svg,style,object,embed,form') ||
              [...node.querySelectorAll('*')].some(el => [...el.attributes].some(a => /^on/i.test(a.name)))) {
            window.__contractMarkdownViolations.push('active node');
          }
          for (const a of node.querySelectorAll('a[href]')) {
            if (!['http:','https:','mailto:'].includes(new URL(a.getAttribute('href'),location.href).protocol)) {
              window.__contractMarkdownViolations.push('unsafe URL');
            }
          }
        }
      });
      window.__contractObserver.observe(document.getElementById('messages'), {subtree:true,childList:true,attributes:true});
    }""")
    prompt.fill('检查Markdown契约')
    page.locator('#send-btn').click()
    wait_run(page, other)
    markdown = page.locator('.msg.assistant .markdown-content').last
    expect(markdown.locator('code')).to_have_count(len(LITERALS) * 2)
    for i, value in enumerate(LITERALS):
        assert markdown.locator('code').nth(i * 2).text_content() == value
        assert markdown.locator('code').nth(i * 2 + 1).text_content() == value + '\n'
    assert RAW in markdown.inner_text()
    for selector in ('h1', 'strong', 'li', 'table', 'a[href="https://example.com"]'):
        assert markdown.locator(selector).count() > 0
    assert page.evaluate('window.__contractMarkdownViolations') == []
    assert not page.evaluate('window.__xss === 1')
    page.evaluate('window.__contractObserver.disconnect()')
    markdown.locator('pre').first.scroll_into_view_if_needed()
    page.screenshot(path=str(output / '04-markdown-code.png'), full_page=True)
    checks.extend(['actual_react_markdown_code_entities_raw_html_and_formatting',
                   'dangerous_html_links_and_streamed_rendering_blocked'])
    open_record_guide(page)
    expect(guide).to_be_visible()
    new_conversation(page)
    expect(guide).to_be_hidden()
    checks.append('guide_cleared_on_session_switch')
