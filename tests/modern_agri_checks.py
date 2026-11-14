"""Real React farming/media acceptance using the existing offline provider fixture."""
from __future__ import annotations

import io
import json
from pathlib import Path
import sqlite3
import wave

from playwright.sync_api import expect

from browser_agri_acceptance import TEXT
from browser_modern_acceptance import request, new_conversation, open_media_review, open_record_guide, select_tab, wait_run


def agri_checks(page, output: Path, home: Path, checks: list[str], frames):
    sid = new_conversation(page)
    assert page.locator('#mode-record, #mode-consult').count() == 0
    before = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    page.locator('#prompt-input').fill('start offline reply')
    page.locator('#send-btn').click()
    page.get_by_text('offline acceptance started', exact=False).wait_for()
    page.get_by_role('button', name='停止当前任务', exact=True).click()
    stopped = wait_run(page, sid, excluding=before, statuses=('cancelled',))
    expect(page.locator('#send-btn')).to_have_attribute('aria-label', '发送')
    assert any(frame.get('type') == 'stop' and frame.get('run_id') == stopped['id'] for frame in frames)
    assert request(page, '/api/agri/records')['data']['records'] == []
    checks.append('native_streamed_agent_stop_with_exact_run_identity')
    before = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    page.locator('#prompt-input').fill('xss-check')
    page.locator('#send-btn').click()
    wait_run(page, sid, excluding=before)
    expect(page.locator('#send-btn')).to_have_attribute('aria-label', '发送')
    page.get_by_text('危险链接', exact=False).wait_for()
    assert page.locator('#messages a[href^="javascript:"], #messages img[onerror]').count() == 0
    assert not page.evaluate('window.__xss === 1')
    checks.append('native_agent_reply_markdown_safety')
    page.locator('#prompt-input').fill('保留现有草稿')
    placeholder = page.locator('#prompt-input').get_attribute('placeholder')
    select_tab(page, '技能')
    page.locator('[data-skill-name="agri-structed"]').get_by_role('button', name='本次使用', exact=True).click()
    open_record_guide(page)
    guide = page.locator('#agri-record-guide')
    guide.wait_for()
    assert page.locator('#prompt-input').input_value() == '保留现有草稿'
    assert page.locator('#prompt-input').get_attribute('placeholder') == placeholder
    assert 'agri-structed' in guide.inner_text() and '明确确认' in guide.inner_text()
    assert page.evaluate('document.activeElement.id') == 'prompt-input'
    page.screenshot(path=str(output / '01-modern-guide.png'), full_page=True)
    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='会话', exact=True).click()
    open_record_guide(page)
    assert page.locator('#prompt-input').is_visible() and guide.is_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    page.screenshot(path=str(output / '02-modern-mobile-guide.png'), full_page=True)
    page.set_viewport_size({'width': 1440, 'height': 1000})
    page.get_by_role('button', name='恢复自动调度', exact=True).click()
    page.locator('#agri-record-guide-close').click()
    assert guide.is_hidden()
    checks.extend(['noncovering_record_guide', 'guide_keeps_selected_skill', 'mobile_guide_no_drawer_overlap'])

    assert page.evaluate('window.__micCalls') == 0
    page.locator('#media-record-btn').click()
    page.wait_for_function("document.querySelector('#media-record-btn').getAttribute('aria-pressed') === 'true'")
    page.wait_for_timeout(1100)  # Record an actual bounded fake-device sample.
    page.locator('#media-record-btn').click()
    open_media_review(page)
    page.locator('.media-attachment').first.wait_for()
    assert page.evaluate('window.__micCalls') == 1
    checks.append('explicit_microphone_and_real_browser_recording')

    page.get_by_role('button', name='连接设置', exact=True).first.click()
    settings = page.get_by_role('dialog', name='连接与执行设置')
    settings.get_by_text('媒体识别独立密钥', exact=True).click()
    key = settings.get_by_label('阿里云DashScope语音识别密钥', exact=True)
    key.fill('offline-acceptance-only-key')
    with page.expect_response(lambda response: response.request.method == 'PATCH' and '/api/config' in response.url):
        key.locator('xpath=ancestor::form[1]').get_by_role('button', name='保存', exact=True).click()
    config = request(page, f'/api/config?sid={sid}')['data']
    assert config['api_keys_configured']['dashscope'] is True
    assert 'offline-acceptance-only-key' not in json.dumps(config)
    page.wait_for_function("element => element.value === ''", arg=key.element_handle())
    settings.get_by_role('button', name='Close', exact=True).click()
    checks.append('session_only_asr_key_not_returned')

    audio = io.BytesIO()
    with wave.open(audio, 'wb') as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000); wav.writeframes(b'\0\0' * 16000)
    page.locator('#media-file-input').set_input_files({'name': 'fixture.wav', 'mimeType': 'audio/wav', 'buffer': audio.getvalue()})
    card = page.locator('.media-attachment').filter(has_text='fixture.wav')
    card.wait_for()
    aid = card.get_attribute('data-attachment-id')
    card.get_by_role('button', name='云端语音转写', exact=True).click()
    page.get_by_role('alertdialog').get_by_role('button', name='取消', exact=True).click()
    assert not (home / 'asr-calls.jsonl').exists()
    card.get_by_role('button', name='手工记录或校对转写', exact=True).click()
    editor = card.locator('[data-transcript-editor]')
    editor.fill('识别前本地草稿')
    card.get_by_role('button', name='云端语音转写', exact=True).click()
    page.get_by_role('alertdialog').get_by_role('button', name='同意并识别', exact=True).click()
    undo = card.get_by_role('button', name='撤销本次识别填入', exact=True)
    undo.wait_for()
    assert editor.input_value() == TEXT
    undo.click()
    assert editor.input_value() == '识别前本地草稿'
    assert request(page, f'/api/attachments/{aid}/metadata')['data']['attachment']['status'] == 'transcribed_unreviewed'
    assert not card.get_by_role('button', name='引用到聊天', exact=True).is_enabled()
    editor.fill(TEXT)
    card.get_by_role('button', name='保存校对文本', exact=True).click()
    card.get_by_role('button', name='取消引用', exact=True).wait_for()
    checks.extend(['cloud_consent_denial_no_request', 'actual_asr_fixture_contract', 'local_fill_undo_no_server_rollback', 'explicit_transcript_review_and_reference'])

    page.locator('[data-agri-open="records"]').click()
    assert request(page, '/api/agri/records')['data']['records'] == []
    before = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    page.locator('#prompt-input').fill('请根据我引用的已校对附件记农事，缺少的内容请问我。')
    page.locator('#send-btn').click()
    wait_run(page, sid, excluding=before)
    variety = json.loads((home / 'variety-check.json').read_text())
    assert variety['tool']['name'] == 'Bash'
    assert 'tools/variety.py' in variety['tool']['input']['command']
    assert '南粳46' in variety['result'] and not variety['result'].startswith('Denied')
    checks.append('real_local_variety_skill_helper_via_native_bash')
    page.locator('#messages').get_by_text('可以补充本次用量及单位，也可以确认先保存。', exact=False).wait_for()
    initial = json.loads((home / 'previews.jsonl').read_text().splitlines()[-1])
    assert initial['amount_kg_per_mu'] is None
    assert request(page, '/api/agri/records')['data']['records'] == []
    assert '附件：fixture.wav' in page.locator('.msg.user .bubble').last.inner_text()
    assert TEXT not in page.locator('.msg.user .bubble').last.inner_text()
    card.get_by_role('button', name='引用到聊天', exact=True).wait_for()
    before = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    page.locator('#prompt-input').fill('本次用量2斤/亩。')
    page.locator('#send-btn').click()
    wait_run(page, sid, excluding=before)
    repaired = json.loads((home / 'previews.jsonl').read_text().splitlines()[-1])
    assert repaired['event_id'] == initial['event_id'] and repaired['amount_kg_per_mu'] == 1
    assert request(page, '/api/agri/records')['data']['records'] == []
    page.screenshot(path=str(output / '03-modern-preview.png'), full_page=True)
    checks.extend(['native_unified_agri_skill', 'missing_dose_followup', 'stable_event_id_and_jin_to_kg', 'compact_user_attachment_bubble', 'no_record_before_commit'])

    request(page, '/api/config', method='PATCH', body={'session_id': sid, 'config': {'permission_mode': 'auto'}})
    old_approval = None
    for accepted in (False, True):
        before = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
        page.locator('#prompt-input').fill('确认保存，已核对少量施肥警告。')
        page.locator('#send-btn').click()
        approval = page.locator('.approval-card')
        approval.wait_for()
        request_id = approval.get_attribute('data-request-id')
        assert request_id and request_id != old_approval
        assert repaired['preview_id'] in approval.inner_text()
        assert request(page, '/api/agri/records')['data']['records'] == []
        approval.get_by_role('button', name='确认' if accepted else '拒绝', exact=True).click()
        wait_run(page, sid, excluding=before, statuses=('completed', 'cancelled'))
        if not accepted: assert request(page, '/api/agri/records')['data']['records'] == []
        old_approval = request_id
    records = request(page, '/api/agri/records')['data']['records']
    assert len(records) == 1
    record = records[0]
    assert record['events'][0]['event_id'] == initial['event_id']
    assert record['events'][0]['quantity']['value'] == 2 and record['events'][0]['quantity']['unit'] == '斤'
    assert any(source.get('attachment_id') == aid for source in record['sources'])
    page.get_by_role('cell', name='2斤/亩（每亩）', exact=True).wait_for()
    page.screenshot(path=str(output / '04-modern-saved-agri.png'), full_page=True)
    with sqlite3.connect(home / 'agri/agri.sqlite3') as connection:
        events = json.loads(connection.execute('SELECT events FROM records WHERE id=?', (record['id'],)).fetchone()[0])
    assert len(events) == 1 and events[0]['event_id'] == initial['event_id']
    assert events[0]['quantity']['value'] == 2 and events[0]['quantity']['unit'] == '斤'
    assert len((home / 'asr-calls.jsonl').read_text().splitlines()) == 1
    checks.extend(['deny_commit_no_write', 'external_host_approval_in_auto_mode', 'sqlite_one_confirmed_event_with_source', 'record_workspace_refresh'])

    new_sid = new_conversation(page)
    assert new_sid != sid
    assert not request(page, f'/api/config?sid={new_sid}')['data']['api_keys_configured']['dashscope']
    assert request(page, '/api/agri/records')['data']['records'][0]['id'] == record['id']
    checks.append('new_conversation_key_isolation_records_retained')
