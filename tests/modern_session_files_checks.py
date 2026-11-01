"""Session file browser acceptance with generated code and real native tools."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shlex
import sys
import uuid

from playwright.sync_api import expect

from browser_modern_acceptance import choose_upload, new_conversation, open_result, open_upload_queue, request, select_tab, wait_run

FACT = b"feature,value\nSOURCE_FILE_FACT,7\n"
SCRIPT = b"print('manual_file_fixture', flush=True)\n"
_rounds = {}


def file_stream(model, system, messages, tool_schemas, config):
    from jjkingcode.core import agent
    rid = config["_web_run_id"]
    step = _rounds.get(rid, 0) + 1
    _rounds[rid] = step
    inputs = config.get("_input_files", [])
    target = "readback.txt" if inputs else "result.txt"
    if step == 1:
        if inputs:
            source = inputs[-1]["path"]
            code = "from pathlib import Path; p=Path(" + repr(source) + "); data=p.read_bytes(); assert b'SOURCE_FILE_FACT' in data; Path('readback.txt').write_bytes(data); print('versioned source read', flush=True)"
        else:
            code = "from pathlib import Path; Path('result.txt').write_text('controlled fixture output', encoding='utf-8'); print('created fixture output', flush=True)"
        yield agent.AssistantTurn(text="", tool_calls=[{"id": "file-native-bash", "name": "Bash", "input": {
            "command": shlex.join([sys.executable, "-c", code]), "timeout": 10}}], in_tokens=1, out_tokens=1)
    elif step == 2:
        assert (Path(config["_worktree_cwd"]) / target).is_file()
        yield agent.AssistantTurn(text="", tool_calls=[{"id": "file-publish", "name": "PublishArtifact", "input": {"file_path": target}}], in_tokens=1, out_tokens=1)
    else:
        text = "原生脚本已读取版本输入并发布真实结果。" if inputs else "已生成可编辑工作文件和不可变结果。"
        yield agent.TextChunk(text)
        yield agent.AssistantTurn(text=text, tool_calls=[], in_tokens=1, out_tokens=1)


def file_checks(page, output, checks):
    sid = new_conversation(page)
    field = page.locator('#prompt-input')
    field.fill('保留文件引用前草稿')
    choose_upload(page, {'name': 'source.csv', 'mimeType': 'text/csv', 'buffer': FACT})
    queue = open_upload_queue(page).locator('[data-upload-id]').filter(has=page.get_by_text('source.csv', exact=True))
    expect(queue).to_have_attribute('data-upload-phase', 'completed')
    page.get_by_role('button', name='取消引用文件：source.csv', exact=True).click()
    expect(page.locator('[data-file-reference]')).to_have_count(0)
    page.get_by_role('button', name='浏览已有文件', exact=True).click()
    dialog = page.get_by_role('dialog', name='会话与上传文件')
    dialog.get_by_role('tab', name='本人上传池', exact=True).wait_for()
    dialog.locator('[data-session-file-path]').filter(has=page.get_by_text('source.csv', exact=True)).click()
    dialog.get_by_text('feature,value\nSOURCE_FILE_FACT,7', exact=False).wait_for()
    assert dialog.locator('script,img[onerror]').count() == 0
    dialog.get_by_role('button', name='引用到本轮对话', exact=True).click()
    expect(field).to_have_value('保留文件引用前草稿')
    assert page.locator('[data-file-reference]').count() == 1
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'] == []
    checks.append('explicit_pool_file_reference_no_model_call_or_draft_overwrite')

    field.fill('')
    page.locator('#send-btn').click()
    first = wait_run(page, sid)
    assert first['status'] == 'completed' and first['retryable']
    assert page.locator('[data-file-reference]').count() == 0
    messages = request(page, f'/api/sessions/{sid}')['data']['messages']
    user = next(message for message in messages if message['role'] == 'user')
    assert user['content'] == '请处理所选资料文件。\n\n资料：source.csv'
    assert 'skill_inputs' not in user['content'] and 'SOURCE_FILE_FACT' not in user['content']
    assets = request(page, f'/api/artifacts?run_id={first["id"]}')['data']['artifacts']
    assert len(assets) == 1 and assets[0]['filename'] == 'readback.txt'
    assert assets[0]['sha256'] == hashlib.sha256(FACT).hexdigest()
    open_result(page, 'readback.txt')
    page.get_by_label('工件预览', exact=True).get_by_text('SOURCE_FILE_FACT', exact=False).wait_for()
    checks.extend(['file_only_prompt_and_short_public_projection', 'agent_generated_bash_reads_actual_pinned_file', 'native_publish_artifact_has_real_hash'])

    page.locator('[data-platform-open="files"]').click()
    page.locator(f'[data-run-id="{first["id"]}"]').click()
    page.get_by_role('button', name='会话／上传文件', exact=True).click()
    dialog = page.get_by_role('dialog', name='会话与上传文件')
    for role in ('skill_inputs', 'skill_outputs', 'artifacts', 'messages.jsonl'):
        dialog.locator(f'[data-session-file-path="{role}"]').wait_for()
    dialog.locator('[data-session-file-path="skill_inputs"]').click()
    listing = [entry for entry in request(page, f'/api/session-files/{sid}?path=skill_inputs')['data']['entries'] if entry['reference']]
    assert len(listing) == 1 and listing[0]['reference']['sha256'] == hashlib.sha256(FACT).hexdigest()
    input_id = listing[0]['reference']['id']
    page.screenshot(path=str(output / '01-session-file-inputs.png'), full_page=True)
    dialog.get_by_role('button', name='Close', exact=True).click()
    original_runs = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    retry = request(page, f'/api/runs/{first["id"]}/retry', method='POST', body={'request_key': uuid.uuid4().hex})['data']
    replay = wait_run(page, sid, excluding=original_runs)
    assert replay['id'] == retry['run_id']
    repeated = [entry for entry in request(page, f'/api/session-files/{sid}?path=skill_inputs')['data']['entries'] if entry['reference']]
    assert len(repeated) == 1 and repeated[0]['reference']['id'] == input_id
    checks.append('v2_retry_reuses_original_immutable_input_version')

    with page.expect_download() as download:
        # The logical history entry is an authorized public-message projection.
        page.get_by_role('button', name='会话／上传文件', exact=True).click()
        dialog = page.get_by_role('dialog', name='会话与上传文件')
        dialog.locator('[data-session-file-path="messages.jsonl"]').click()
        dialog.get_by_role('link', name='下载原文件', exact=True).click()
    history = output / 'messages.jsonl'
    download.value.save_as(history)
    rows = [json.loads(line) for line in history.read_text(encoding='utf-8').splitlines()]
    assert any(row['role'] == 'user' and row['content'] == user['content'] for row in rows)
    assert all('model_content' not in row for row in rows)
    dialog.get_by_role('button', name='Close', exact=True).click()
    checks.append('public_jsonl_history_download_not_model_content')

    # Importing code is a copy, not execution. A later explicit run uses the
    # existing save/snapshot/native-Bash execution flow, not another scheduler.
    choose_upload(page, {'name': 'source.py', 'mimeType': 'text/x-python', 'buffer': SCRIPT})
    expect(open_upload_queue(page).locator('[data-upload-id]').filter(has=page.get_by_text('source.py', exact=True))).to_have_attribute('data-upload-phase', 'completed')
    before = [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    page.get_by_role('button', name='会话／上传文件', exact=True).click()
    dialog = page.get_by_role('dialog', name='会话与上传文件')
    dialog.get_by_role('tab', name='本人上传池', exact=True).click()
    dialog.locator('[data-session-file-path]').filter(has=page.get_by_text('source.py', exact=True)).click()
    dialog.get_by_label('复制后的任务相对路径', exact=True).fill('imported.py')
    dialog.get_by_role('button', name='复制到当前任务', exact=True).click()
    editor = page.locator('[data-file-editor]')
    expect(editor).to_have_value(SCRIPT.decode())
    assert [run['id'] for run in request(page, f'/api/runs?session_id={sid}')['data']['runs']] == before
    checks.append('import_script_copies_without_auto_execution_or_overwriting_source')
    page.get_by_text('运行已保存的脚本（创建新任务副本）', exact=True).click()
    page.get_by_role('button', name='运行已保存版本', exact=True).click()
    page.get_by_role('alertdialog').get_by_role('button', name='确认运行', exact=True).click()
    executed = wait_run(page, sid, excluding=before)
    assert executed['kind'] == 'command' and executed['exit_code'] == 0
    page.get_by_text('manual_file_fixture', exact=False).last.wait_for()
    checks.append('manual_imported_script_runs_via_existing_native_executor')

    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('button', name='会话／上传文件', exact=True).click()
    dialog = page.get_by_role('dialog', name='会话与上传文件')
    expect(dialog).to_be_visible()
    dialog.evaluate('''async (element) => {
        const finite = element.getAnimations({subtree: true}).filter(animation =>
            Number.isFinite(animation.effect?.getComputedTiming().endTime));
        await Promise.all(finite.map(animation => animation.finished.catch(() => {})));
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }''')
    page.wait_for_function('''(element) => {
        const rect = element.getBoundingClientRect();
        return getComputedStyle(element).opacity === '1' && rect.left >= 0 && rect.top >= 0
            && rect.right <= innerWidth && rect.bottom <= innerHeight
            && element.scrollWidth <= element.clientWidth + 1;
    }''', arg=dialog.element_handle())
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    page.screenshot(path=str(output / '02-session-file-mobile.png'), full_page=True)
    dialog.get_by_role('button', name='Close', exact=True).click()
    page.set_viewport_size({'width': 1440, 'height': 1000})
    checks.append('dual_directory_modal_mobile_without_nested_drawer_overlap')
