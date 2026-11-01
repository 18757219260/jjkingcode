"""Modern UI equivalent of the native file/approval/log/snapshot acceptance flow."""
from __future__ import annotations

import json
from pathlib import Path
import time
from urllib.parse import urlparse

PROGRAM = """from pathlib import Path
import time
print('p0-start', flush=True)
print('<script>window.__consoleXss=1</script>', flush=True)
print('api_key=not-a-real-key-for-test', flush=True)
time.sleep(4)
Path('p0-result.csv').write_text('case,value\nA,42\n', encoding='utf-8')
print('p0-done', flush=True)
"""
from browser_modern_acceptance import request, select_tab, new_conversation, select_session


def wait_status(page, rid, expected, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = request(page, '/api/runs/' + rid)['data']
        if run['status'] == expected: return run
        if run['status'] in {'completed', 'failed', 'cancelled', 'interrupted'}:
            raise AssertionError(('unexpected run terminal', expected, run))
        time.sleep(.1)
    raise AssertionError(('run timeout', rid, expected))


def open_files(page, rid, path=None):
    select_tab(page, '文件')
    choose = page.get_by_role('button', name='选择任务', exact=True)
    if choose.count(): choose.click()
    page.locator(f'[data-run-id="{rid}"]').click()
    page.get_by_label('新文件相对路径', exact=True).wait_for()
    if path:
        editor = page.locator('[data-file-editor]')
        # An unsaved local new-file draft is intentionally absent from server files.
        if page.get_by_role('heading', name=path, exact=True).count() and editor.count():
            return
        page.get_by_text(Path(path).name, exact=True).first.locator('xpath=ancestor::button[1]').click()
        page.get_by_role('heading', name=path, exact=True).wait_for()
        editor.wait_for()


def create_file(page, rid, name, text):
    open_files(page, rid)
    page.get_by_label('新文件相对路径', exact=True).fill(name)
    page.get_by_role('button', name='新建文本文件', exact=True).click()
    page.locator('[data-file-editor]').fill(text)


def save(page, rid, path, expected):
    with page.expect_response(lambda response: response.request.method == 'PUT' and urlparse(response.url).path == f'/api/runs/{rid}/file') as response:
        page.get_by_role('button', name='保存文件', exact=True).click()
    assert response.value.status == 200, response.value.text()
    assert request(page, f'/api/runs/{rid}/file?path={path}')['data']['text'] == expected


def execute(page):
    details = page.get_by_text('运行已保存的脚本（创建新任务副本）', exact=True)
    if not details.locator('..').evaluate('element => element.open'): details.click()
    page.get_by_role('button', name='运行已保存版本', exact=True).click()
    with page.expect_response(lambda response: response.request.method == 'POST' and urlparse(response.url).path.endswith('/execute')) as response:
        page.get_by_role('alertdialog').get_by_role('button', name='确认运行', exact=True).click()
    payload = response.value.json()
    assert response.value.status == 200 and payload['accepted'], payload
    return payload['run_id']


def retry(page, rid):
    select_tab(page, '任务')
    # Files -> task detail selects the same run; a list can also open it directly.
    row = page.locator(f'[data-run-id="{rid}"]')
    if row.count(): row.click()
    page.get_by_role('button', name='重新执行', exact=True).click()
    with page.expect_response(lambda response: response.request.method == 'POST' and urlparse(response.url).path.endswith('/retry')) as response:
        page.get_by_role('alertdialog').get_by_role('button', name='确认重新执行', exact=True).click()
    assert response.value.status == 200, response.value.text()
    return response.value.json()['run_id']


def mode(page, sid, value):
    request(page, '/api/config', method='PATCH', body={'session_id': sid, 'config': {'permission_mode': value}})


def workspace_checks(page, output, checks, sid, source, restart):
    source_id = source['id']
    page.set_viewport_size({'width': 1440, 'height': 1000})
    create_file(page, source_id, 'analysis.py', PROGRAM)
    select_tab(page, '任务')
    open_files(page, source_id, 'analysis.py')
    assert page.locator('[data-file-editor]').input_value() == PROGRAM
    save(page, source_id, 'analysis.py', PROGRAM)
    checks.extend(['owned_file_tree', 'draft_survives_tab_navigation', 'conditional_new_file_save'])
    page.screenshot(path=str(output / '04-modern-file-editor.png'), full_page=True)

    mode(page, sid, 'manual')
    rejected = execute(page)
    approval = page.locator('.approval-card'); approval.wait_for()
    first = approval.get_attribute('data-request-id')
    assert 'p0-result.csv' not in [entry['name'] for entry in request(page, f'/api/runs/{rejected}/files')['data']['entries']]
    approval.get_by_role('button', name='拒绝', exact=True).click()
    wait_status(page, rejected, 'cancelled')
    assert request(page, f'/api/runs/{rejected}/logs')['data']['entries'] == []
    checks.append('denied_native_execution_never_starts')

    page.get_by_role('button', name='任务详情', exact=True).click()
    active = retry(page, rejected)
    approval = page.locator('.approval-card'); approval.wait_for()
    assert approval.get_attribute('data-request-id') != first
    approval.get_by_role('button', name='确认', exact=True).click()
    console = page.locator('[data-run-console]')
    console.filter(has_text='p0-start').wait_for()
    assert request(page, '/api/runs/' + active)['data']['status'] == 'running'
    assert 'not-a-real-key-for-test' not in console.inner_text() and '[hidden]' in console.inner_text()
    assert not page.evaluate('window.__consoleXss === 1')
    checks.extend(['fresh_native_approval', 'real_stdout_visible_before_exit', 'plain_text_redacted_console'])
    page.screenshot(path=str(output / '05-modern-live-output.png'), full_page=True)
    assert new_conversation(page) != sid
    select_session(page, sid)
    open_files(page, active)
    assert wait_status(page, active, 'completed')['exit_code'] == 0
    checks.append('active_run_survives_conversation_switch')
    open_files(page, active, 'p0-result.csv')
    page.get_by_role('button', name='发布为结果', exact=True).click()
    page.get_by_role('cell', name='42', exact=True).wait_for()
    published = request(page, f'/api/artifacts?run_id={active}')['data']['artifacts']
    assert len(published) == 1 and published[0]['metadata']['origin'] == 'user_publish'
    assert len(request(page, f'/api/artifacts?run_id={source_id}')['data']['artifacts']) == 5
    checks.append('manual_immutable_file_publication')

    edited = PROGRAM.replace('A,42', 'A,99')
    open_files(page, active, 'analysis.py'); page.locator('[data-file-editor]').fill(edited)
    save(page, active, 'analysis.py', edited)
    page.get_by_role('button', name='任务详情', exact=True).click()
    replay = retry(page, active)
    page.locator('.approval-card').get_by_role('button', name='确认', exact=True).click()
    restored = wait_status(page, replay, 'completed')
    assert restored['parent_run_id'] == active
    assert 'A,42' in request(page, f'/api/runs/{replay}/file?path=p0-result.csv')['data']['text']
    assert 'A,99' in request(page, f'/api/runs/{active}/file?path=analysis.py')['data']['text']
    checks.append('retry_uses_original_snapshot_not_edited_workspace')

    mode(page, sid, 'accept-all')
    failing_program = "import sys\nprint('specific failure', file=sys.stderr)\nsys.exit(7)\n"
    create_file(page, source_id, 'fail.py', failing_program); save(page, source_id, 'fail.py', failing_program)
    failed = execute(page)
    assert wait_status(page, failed, 'failed')['exit_code'] == 7
    assert any(entry['stream'] == 'stderr' and 'specific failure' in entry['text'] for entry in request(page, f'/api/runs/{failed}/logs')['data']['entries'])
    checks.append('nonzero_exit_is_failed_with_stderr')
    slow_program = "import time\nfrom pathlib import Path\nprint('ready-to-stop', flush=True)\ntime.sleep(30)\nPath('late.txt').write_text('late')\n"
    create_file(page, source_id, 'slow.py', slow_program); save(page, source_id, 'slow.py', slow_program)
    stopped = execute(page)
    page.locator('[data-run-console]').filter(has_text='ready-to-stop').wait_for()
    page.locator('#send-btn').click()
    state = wait_status(page, stopped, 'cancelled')
    assert state['termination_confirmed'] is True
    assert 'late.txt' not in [entry['name'] for entry in request(page, f'/api/runs/{stopped}/files')['data']['entries']]
    checks.append('controlled_cancel_confirms_stop_and_no_late_file')

    open_files(page, source_id, 'analysis.py')
    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='工作台', exact=True).click()
    draft = PROGRAM + '\n# mobile draft\n'
    page.locator('[data-file-editor]').fill(draft)
    select_tab(page, '任务'); open_files(page, source_id, 'analysis.py')
    assert page.locator('[data-file-editor]').input_value() == draft
    page.locator('[data-file-editor]').scroll_into_view_if_needed()
    page.screenshot(path=str(output / '06-modern-mobile-editor.png'), full_page=True)
    save(page, source_id, 'analysis.py', draft)
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='对话', exact=True).click()
    send = page.locator('#send-btn').bounding_box()
    assert send['x'] >= 0 and send['x'] + send['width'] <= 391
    checks.append('mobile_draft_persists_and_composer_accessible')

    page.set_viewport_size({'width': 1440, 'height': 1000})
    mode(page, sid, 'manual')
    open_files(page, source_id, 'analysis.py')
    waiting = execute(page)
    approval = page.locator('.approval-card'); approval.wait_for()
    expired = approval.get_attribute('data-request-id')
    state = request(page, '/api/runs/' + waiting)['data']
    assert state['status'] == 'waiting_approval'
    assert {entry['path'] for entry in state['input_manifest']} == {'analysis.py'}
    restart(crash=True)  # No child script exists while waiting for approval.
    page.reload(wait_until='domcontentloaded')
    page.locator('#login-overlay').wait_for(state='hidden')
    select_session(page, sid)
    state = request(page, '/api/runs/' + waiting)['data']
    assert state['status'] == 'interrupted' and state['editable'] is False
    assert request(page, '/api/approve', method='POST', body={'session_id': sid, 'request_id': expired, 'granted': True}, allow_error=True)['status'] == 409
    assert request(page, f'/api/runs/{waiting}/logs')['data']['entries'] == []
    open_files(page, waiting, 'analysis.py')
    assert page.locator('[data-file-editor]').get_attribute('readonly') is not None
    page.get_by_role('button', name='任务详情', exact=True).click()
    recovered = retry(page, waiting)
    approval = page.locator('.approval-card'); approval.wait_for()
    assert approval.get_attribute('data-request-id') != expired
    approval.get_by_role('button', name='确认', exact=True).click()
    wait_status(page, recovered, 'completed')
    assert 'A,42' in request(page, f'/api/runs/{recovered}/file?path=p0-result.csv')['data']['text']
    open_files(page, recovered)
    with page.expect_download() as download:
        page.get_by_role('button', name='下载已保留日志', exact=True).click()
    log = Path(download.value.path()).read_text(encoding='utf-8')
    assert 'p0-start' in log and 'p0-done' in log and 'not-a-real-key-for-test' not in log
    page.screenshot(path=str(output / '07-modern-restarted-execution.png'), full_page=True)
    checks.extend(['only_explicit_input_manifest', 'crash_restart_marks_interrupted_no_replay', 'expired_approval_rejected', 'manual_retry_fresh_approval', 'retained_logs_download'])
