"""Browser upload queue acceptance; actual HTTP, bytes, files and SQLite."""
from __future__ import annotations

import hashlib
from urllib.parse import urlparse

from playwright.sync_api import expect

from browser_modern_acceptance import choose_upload, new_conversation, open_media_review, open_upload_queue, request, select_session


def uploads_checks(page, output, checks):
    sid = new_conversation(page)
    field = page.locator('#prompt-input')
    field.fill('保留上传前草稿')
    sent = []
    page.on('request', lambda req: sent.append((req.method, urlparse(req.url).path)) if '/api/uploads/' in req.url else None)
    page.evaluate("""() => {
      window.__uploadProgress = [];
      const open = XMLHttpRequest.prototype.open;
      const send = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function(method, url, ...rest) {
        this.__queueUpload = method === 'PUT' && String(url).includes('/api/uploads/');
        return open.call(this, method, url, ...rest);
      };
      XMLHttpRequest.prototype.send = function(body) {
        if (this.__queueUpload) this.upload.addEventListener('progress', event => {
          if (window.__uploadProgress.length < 1000) window.__uploadProgress.push({loaded:event.loaded,total:event.total});
        });
        return send.call(this, body);
      };
    }""")

    def row(name):
        return open_upload_queue(page).locator('[data-upload-id]').filter(has=page.get_by_text(name, exact=True))

    def choose(name, content, mime='application/octet-stream'):
        choose_upload(page, {'name': name, 'mimeType': mime, 'buffer': content})

    def complete(name):
        expect(row(name)).to_have_attribute('data-upload-phase', 'completed', timeout=30000)

    def clear_queue():
        page.get_by_role('button', name='清理已结束项目', exact=True).click()

    assert page.locator('#media-file-input').get_attribute('multiple') is not None
    assert page.locator('#media-camera-input').get_attribute('capture') == 'environment'
    checks.append('multi_file_picker_and_explicit_camera_entry')
    binary = b'transport-only\n' * (9 * 1024 * 1024 // 15) + b'end'
    choose_upload(page, [
        {'name': 'field.txt', 'mimeType': 'text/plain', 'buffer': '田间验收文本，非正式农事记录。'.encode()},
        {'name': 'dataset.bin', 'mimeType': 'application/octet-stream', 'buffer': binary},
        {'name': 'empty.wav', 'mimeType': 'audio/wav', 'buffer': b''},
    ])
    complete('field.txt'); complete('dataset.bin')
    expect(row('empty.wav')).to_have_attribute('data-upload-phase', 'failed')
    expect(field).to_have_value('保留上传前草稿')
    assert page.locator('.media-attachment').filter(has_text='field.txt').count() == 0
    assert page.locator('[data-file-reference]').filter(has_text='field.txt').count() == 1
    assert page.locator('[data-file-reference]').filter(has_text='dataset.bin').count() == 1
    assert page.locator('.media-attachment').filter(has_text='dataset.bin').count() == 0
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'] == []
    assert request(page, '/api/agri/records')['data']['records'] == []
    progress = page.evaluate('window.__uploadProgress')
    assert progress and any(event['loaded'] > 0 for event in progress)
    assert all(event['loaded'] <= 750 * 1024 for event in progress)
    row('dataset.bin').click()
    with page.expect_download() as download:
        page.get_by_label('工件预览', exact=True).get_by_role('link', name='下载原文件', exact=True).click()
    destination = output / 'dataset.bin'
    download.value.save_as(destination)
    assert hashlib.sha256(destination.read_bytes()).hexdigest() == hashlib.sha256(binary).hexdigest()
    page.screenshot(path=str(output / '01-upload-mixed-queue.png'), full_page=True)
    checks.extend(['mixed_valid_invalid_files_independent_outcomes', 'real_xhr_chunk_progress_and_gt_8mib_data',
                   'chat_media_and_private_data_separate', 'actual_hash_verified_download', 'upload_no_auto_send_cloud_or_farming_commit'])
    row('empty.wav').get_by_role('button', name='取消上传：empty.wav', exact=True).click()
    expect(row('empty.wav')).to_have_attribute('data-upload-phase', 'cancelled')
    clear_queue()

    # A lost chunk request must not silently create another attachment/intent.
    fault = {'used': False}
    def fail_once(route):
        if not fault['used']:
            fault['used'] = True
            route.abort('failed')
        else:
            route.continue_()
    pattern = '**/api/uploads/*/chunks/*'
    page.route(pattern, fail_once)
    choose('retry.wav', b'synthetic audio transport bytes', 'audio/wav')
    expect(row('retry.wav')).to_have_attribute('data-upload-phase', 'unknown')
    row('retry.wav').get_by_role('button', name='核实结果', exact=True).click()
    expect(row('retry.wav')).to_have_attribute('data-upload-phase', 'paused')
    row('retry.wav').get_by_role('button', name='重试上传：retry.wav', exact=True).click()
    complete('retry.wav')
    page.unroute(pattern, fail_once)
    intents = request(page, f'/api/uploads?session_id={sid}')['data']['uploads']
    assert len([item for item in intents if item['filename'] == 'retry.wav']) == 1
    assert page.locator('.media-attachment').filter(has_text='retry.wav').count() == 1
    checks.append('failed_chunk_status_reconciliation_and_idempotent_retry')
    clear_queue()

    # Commit succeeds but its response is lost: cancel must report completion,
    # not delete the already committed media or pretend it was cancelled.
    def lose_receipt(route):
        response = route.fetch()
        assert response.status == 200
        route.abort('failed')
    final_pattern = '**/api/uploads/*/finalize'
    page.route(final_pattern, lose_receipt)
    choose('receipt.wav', b'completed before cancel', 'audio/wav')
    expect(row('receipt.wav')).to_have_attribute('data-upload-phase', 'unknown')
    row('receipt.wav').get_by_role('button', name='取消上传：receipt.wav', exact=True).click()
    complete('receipt.wav')
    assert page.locator('.media-attachment').filter(has_text='receipt.wav').count() == 1
    page.unroute(final_pattern, lose_receipt)
    checks.append('cancel_after_commit_preserves_result_and_reports_completed')
    clear_queue()

    # Keep one confirmed block, refresh away browser File objects, then restore.
    resume_bytes = b'R' * (750 * 1024 * 2) + b'original-tail-1234'
    failed = {'used': False}
    def interrupt_second(route):
        if urlparse(route.request.url).path.endswith('/chunks/1') and not failed['used']:
            failed['used'] = True
            route.abort('failed')
        else:
            route.continue_()
    page.route(pattern, interrupt_second)
    choose('resume.bin', resume_bytes)
    expect(row('resume.bin')).to_have_attribute('data-upload-phase', 'unknown')
    intent = next(item for item in request(page, f'/api/uploads?session_id={sid}')['data']['uploads'] if item['filename'] == 'resume.bin')
    assert [part['number'] for part in intent['parts']] == [0]
    assert len(intent['chunk_hashes']) == 3
    page.unroute(pattern, interrupt_second)
    page.on('dialog', lambda dialog: dialog.accept())
    page.reload(wait_until='domcontentloaded')
    select_session(page, sid)
    open_upload_queue(page)
    if page.get_by_role('button', name='恢复上传记录', exact=True).count() > 0:
        page.get_by_role('button', name='恢复上传记录', exact=True).click()
    expect(row('resume.bin')).to_have_attribute('data-upload-phase', 'awaiting_file')
    wrong = resume_bytes[:-1] + b'X'
    with page.expect_file_chooser() as chooser:
        row('resume.bin').get_by_role('button', name='重新选择原文件', exact=True).click()
    chooser.value.set_files({'name': 'resume.bin', 'mimeType': 'application/octet-stream', 'buffer': wrong})
    expect(row('resume.bin')).to_have_attribute('data-upload-phase', 'unknown')
    row('resume.bin').get_by_text('重新选择的文件与原始分块指纹不一致，或旧上传没有完整指纹；请取消后重新上传。', exact=True).wait_for()
    with page.expect_file_chooser() as chooser:
        row('resume.bin').get_by_role('button', name='重新选择原文件', exact=True).click()
    chooser.value.set_files({'name': 'resume.bin', 'mimeType': 'application/octet-stream', 'buffer': resume_bytes})
    complete('resume.bin')
    assert sum(method == 'PUT' and path == f'/api/uploads/{intent["id"]}/chunks/0' for method, path in sent) == 1
    asset = next(item for item in request(page, '/api/data-assets')['data']['assets'] if item['filename'] == 'resume.bin')
    assert asset['sha256'] == hashlib.sha256(resume_bytes).hexdigest()
    checks.extend(['refresh_reselects_file_and_restores_confirmed_chunks', 'changed_unsent_bytes_rejected_by_complete_manifest',
                   'resume_only_sends_missing_chunks_and_keeps_final_hash'])
    clear_queue()

    # An accepted upload may finish for A while B is active; its card belongs to A.
    held = []
    field.fill('后台上传时保留的草稿')
    def hold_chunk(route):
        held.append(route)
    page.route(pattern, hold_chunk)
    choose('background.wav', b'background upload fixture', 'audio/wav')
    expect(row('background.wav')).to_have_attribute('data-upload-phase', 'uploading')
    page.wait_for_timeout(100)
    assert held
    other = new_conversation(page)
    assert other != sid
    assert page.locator('.media-attachment').filter(has_text='background.wav').count() == 0
    held[0].continue_()
    page.unroute(pattern, hold_chunk)
    open_upload_queue(page)
    page.get_by_role('checkbox', name='显示其他会话（1）', exact=True).check()
    complete('background.wav')
    assert page.locator('.media-attachment').filter(has_text='background.wav').count() == 0
    select_session(page, sid)
    open_media_review(page)
    page.locator('.media-attachment').filter(has_text='background.wav').wait_for()
    expect(field).to_have_value('后台上传时保留的草稿')
    checks.append('background_upload_keeps_original_session_and_draft')

    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='对话', exact=True).click()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    assert page.locator('#send-btn').is_visible() and page.locator('#prompt-input').is_visible()
    page.screenshot(path=str(output / '02-upload-mobile.png'), full_page=True)
    checks.append('upload_queue_camera_and_composer_mobile_layout')
    page.set_viewport_size({'width': 1440, 'height': 1000})
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'] == []
