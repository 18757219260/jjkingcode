"""Local map quote -> native read/approval/execution -> original-input retry."""
from __future__ import annotations

import json
import shlex
import sys
import time
import uuid
from urllib.parse import urlparse

from playwright.sync_api import expect

from browser_modern_acceptance import choose_upload, new_conversation, open_map_inputs, open_upload_queue, request, select_session, select_tab

_rounds = {}


def maps_stream(model, system, messages, tool_schemas, config):
    from jjkingcode.core import agent
    rid = config["_web_run_id"]
    step = _rounds.get(rid, 0) + 1
    _rounds[rid] = step
    source = next(item for item in config["_input_files"] if item.get("role") == "map_aoi")
    if step == 1:
        calls = [{"id": "map-native-read", "name": "Read", "input": {"file_path": source["path"]}}]
    elif step == 2:
        code = "from pathlib import Path; import hashlib,json; data=Path(" + repr(source["path"]) + ").read_bytes(); value=json.loads(data); Path('map-result.csv').write_text('features,sha256\\n' + str(len(value['features'])) + ',' + hashlib.sha256(data).hexdigest() + '\\n', encoding='utf-8'); print('AOI input read through the existing executor', flush=True)"
        calls = [{"id": "map-native-bash", "name": "Bash", "input": {"command": shlex.join([sys.executable, "-c", code]), "timeout": 10}}]
    elif step == 3:
        calls = [{"id": "map-native-publish", "name": "PublishArtifact", "input": {"file_path": "map-result.csv"}}]
    else:
        text = "已用原执行器读取固定地图输入并发布真实核验结果；未新增面积或NDVI工具。"
        yield agent.TextChunk(text)
        yield agent.AssistantTurn(text=text, tool_calls=[], in_tokens=1, out_tokens=1)
        return
    yield agent.AssistantTurn(text="", tool_calls=calls, in_tokens=1, out_tokens=1)


def approved_run(page, sid, *, excluding=()):
    deadline = time.monotonic() + 30
    approved = set()
    while time.monotonic() < deadline:
        card = page.locator('.approval-card')
        if card.count() and card.first.is_visible():
            identifier = card.first.get_attribute('data-request-id')
            if identifier not in approved:
                card.first.get_by_role('button', name='确认', exact=True).click()
                approved.add(identifier)
        runs = request(page, f'/api/runs?session_id={sid}')['data']['runs']
        run = next((item for item in runs if item['id'] not in excluding), None)
        if run and run['status'] == 'completed':
            return run, approved
        if run and run['status'] in {'failed', 'cancelled', 'interrupted'}:
            raise AssertionError(('unexpected map run termination', run))
        page.wait_for_timeout(100)
    raise AssertionError('map native run did not finish within its bounded lifecycle')


def map_checks(page, output, checks):
    sid = new_conversation(page)
    page.locator('#prompt-input').fill('保留地图引用前的草稿')
    point = {"type": "Feature", "properties": {"name": "未选择的导入点"}, "geometry": {"type": "Point", "coordinates": [120.01, 30.01]}}
    choose_upload(page, {'name': 'map-source.geojson', 'mimeType': 'application/geo+json', 'buffer': json.dumps(point, ensure_ascii=False).encode()})
    queue = open_upload_queue(page).locator('[data-upload-id]').filter(has=page.get_by_text('map-source.geojson', exact=True))
    expect(queue).to_have_attribute('data-upload-phase', 'completed')
    page.get_by_role('button', name='取消引用文件：map-source.geojson', exact=True).click()
    page.locator('[data-platform-open="map"]').click()
    workspace = page.get_by_label('独立地图工作区', exact=True)
    open_map_inputs(page)
    workspace.get_by_role('button', name='选择矢量原件／配套文件', exact=True).click()
    picker = page.get_by_role('dialog', name='选择地图导入原件')
    picker.locator('[data-session-file-path]').filter(has=page.get_by_text('map-source.geojson', exact=True)).click()
    picker.get_by_role('button', name='加入地图导入清单', exact=True).click()
    picker.get_by_role('button', name='完成选择（1个文件）', exact=True).click()
    with page.expect_response(lambda response: response.request.method == 'POST' and urlparse(response.url).path == f'/api/map-imports/{sid}') as imported:
        workspace.get_by_role('button', name='导入为地图图层', exact=True).click()
    assert imported.value.status == 200, imported.value.text()
    assert imported.value.json()['data']['features'] == [point]
    workspace.get_by_text('已加入地图图层：1个要素、1个顶点。', exact=False).wait_for()
    workspace.get_by_label('地图图层和引用要素').get_by_text('选择要引用的要素', exact=False).click()
    expect(workspace.get_by_role('checkbox', name='引用要素 1：未选择的导入点')).not_to_be_checked()
    assert page.locator('[data-file-reference],[data-map-reference]').count() == 0
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'] == []
    expect(page.locator('#prompt-input')).to_have_value('保留地图引用前的草稿')
    checks.extend(['real_upload_and_dual_space_picker_import_geojson_through_bounded_worker', 'import_does_not_quote_all_features_or_send_prompt'])
    workspace.get_by_label('地图定位经度', exact=True).fill('120')
    workspace.get_by_label('地图定位纬度', exact=True).fill('30')
    workspace.get_by_role('button', name='定位坐标', exact=True).click()
    workspace.get_by_role('button', name='标记点绘制', exact=True).click()
    canvas = workspace.get_by_label('GeoJSON结果地图', exact=True)
    box = canvas.bounding_box()
    canvas.click(position={'x': box['width'] / 2, 'y': box['height'] / 2})
    expect(workspace.get_by_label('地图引用范围', exact=True)).to_have_value('features')
    workspace.get_by_label('地图引用名称', exact=True).fill('初始地图')
    workspace.get_by_text('将引用 1 个要素、1 个顶点', exact=False).wait_for()
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'] == []
    checks.append('standalone_leaflet_map_draws_without_artifact_or_agent_run')
    with page.expect_response(lambda response: response.request.method == 'POST' and urlparse(response.url).path == f'/api/map-packets/{sid}') as response:
        workspace.get_by_role('button', name='从地图发送到对话', exact=True).click()
    info = response.value.json()
    assert response.value.status == 200, info
    expect(page.locator('#prompt-input')).to_have_value('保留地图引用前的草稿')
    expect(page.locator('[data-map-reference]')).to_have_attribute('data-map-reference', info['reference']['packet_id'])
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'] == []
    detail = request(page, f'/api/map-packets/{sid}/{info["reference"]["packet_id"]}?sha256={info["reference"]["sha256"]}')['data']
    assert detail['snapshot']['origin']['selection'] == 'features'
    assert detail['snapshot']['crs'] == 'EPSG:4326'
    assert len(detail['snapshot']['features']['features']) == 1
    checks.extend(['map_quote_creates_immutable_packet_and_aoi_without_overwriting_or_sending', 'quoted_geometry_and_viewport_are_versioned_wgs84'])
    page.screenshot(path=str(output / '01-local-map-and-reference.png'), full_page=True)

    request(page, '/api/config', method='PATCH', body={'session_id': sid, 'config': {'permission_mode': 'manual'}})
    page.locator('#prompt-input').fill('')
    page.locator('#send-btn').click()
    original, approvals = approved_run(page, sid)
    assert approvals and original['retryable']
    expect(page.locator('[data-map-reference]')).to_have_count(0)
    public = request(page, f'/api/sessions/{sid}')['data']['messages']
    user = next(item for item in public if item['role'] == 'user')
    assert user['content'] == '请处理所选地图范围。\n\n地图：初始地图（1个要素，WGS84）'
    assert '"coordinates"' not in json.dumps(public, ensure_ascii=False)
    assert 'MAP_CONTEXT' not in json.dumps(public)
    assets = request(page, f'/api/artifacts?run_id={original["id"]}')['data']['artifacts']
    assert len(assets) == 1 and assets[0]['filename'] == 'map-result.csv'
    first_result = request(page, f'/api/runs/{original["id"]}/file?path=map-result.csv')['data']['text']
    assert info['aoi_file']['sha256'] in first_result
    checks.extend(['map_only_prompt_native_read_real_bash_and_publish', 'native_permissions_not_granted_by_map_quote', 'public_tool_history_does_not_echo_private_aoi'])

    page.locator('[data-platform-open="map"]').click()
    open_map_inputs(page)
    workspace.get_by_label('地图引用名称', exact=True).fill('更新后的地图')
    # The canvas survives navigation; a changed viewport is another explicit snapshot.
    workspace.get_by_label('地图定位经度', exact=True).fill('110')
    workspace.get_by_label('地图定位纬度', exact=True).fill('35')
    workspace.get_by_role('button', name='定位坐标', exact=True).click()
    workspace.get_by_role('button', name='标记点绘制', exact=True).click()
    canvas = workspace.get_by_label('GeoJSON结果地图', exact=True)
    box = canvas.bounding_box()
    canvas.click(position={'x': box['width'] / 2, 'y': box['height'] / 2})
    expect(workspace.get_by_label('地图引用范围', exact=True)).to_have_value('features')
    with page.expect_response(lambda response: response.request.method == 'POST' and urlparse(response.url).path == f'/api/map-packets/{sid}') as response:
        workspace.get_by_role('button', name='从地图发送到对话', exact=True).click()
    newer = response.value.json()
    assert response.value.status == 200 and newer['reference'] != info['reference']
    previous_runs = [item['id'] for item in request(page, f'/api/runs?session_id={sid}')['data']['runs']]
    request(page, f'/api/runs/{original["id"]}/retry', method='POST', body={'request_key': uuid.uuid4().hex})
    repeated, fresh_approvals = approved_run(page, sid, excluding=previous_runs)
    assert repeated['parent_run_id'] == original['id'] and fresh_approvals and not approvals.intersection(fresh_approvals)
    assert request(page, f'/api/runs/{repeated["id"]}/file?path=map-result.csv')['data']['text'] == first_result
    expect(page.locator('[data-map-reference]')).to_have_attribute('data-map-reference', newer['reference']['packet_id'])
    checks.append('v3_retry_reads_original_aoi_not_newer_canvas_or_reference')

    other = new_conversation(page)
    page.locator('[data-platform-open="map"]').click()
    open_map_inputs(page)
    workspace.get_by_text('请先完成绘制', exact=False).wait_for()
    assert page.locator('[data-map-reference]').count() == 0
    select_session(page, sid)
    page.locator('[data-platform-open="map"]').click()
    open_map_inputs(page)
    workspace.get_by_label('地图引用名称', exact=True).wait_for()
    expect(workspace.get_by_label('地图引用名称', exact=True)).to_have_value('更新后的地图')
    assert other != sid
    checks.append('map_drafts_and_references_are_scoped_to_conversation')
    cancel_drawing = workspace.get_by_role('button', name='取消绘制', exact=True)
    if cancel_drawing.count():
        cancel_drawing.click()
    expect(cancel_drawing).to_have_count(0)
    canvas = workspace.get_by_label('GeoJSON结果地图', exact=True)
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    canvas.click(trial=True, position={'x': box['width'] * .3, 'y': box['height'] * .65})
    box = canvas.bounding_box()
    page.evaluate('''() => {
        const map = document.querySelector('[aria-label="独立地图工作区"] .leaflet-container');
        window.__mapDragDiagnostic = {events: [], pointerEvents: getComputedStyle(document.body).pointerEvents,
            initialTransform: map.querySelector('.leaflet-map-pane').style.transform};
        for (const type of ['mousedown', 'mousemove', 'mouseup']) document.addEventListener(type, event => {
            if (window.__mapDragDiagnostic.events.length < 30) window.__mapDragDiagnostic.events.push({
                type, buttons: event.buttons, inMap: map.contains(event.target), target: String(event.target.className), x: event.clientX, y: event.clientY});
        }, {capture: true});
    }''')
    page.mouse.move(box['x'] + box['width'] * .3, box['y'] + box['height'] * .65)
    page.mouse.down()
    page.mouse.move(box['x'] + box['width'] * .3 + 60, box['y'] + box['height'] * .65 + 40, steps=12)
    page.mouse.up()
    page.wait_for_function('''() => {
        const pane = document.querySelector('[aria-label="独立地图工作区"] .leaflet-map-pane');
        const transform = pane?.style.transform;
        const old = window.__mapPanStable;
        window.__mapPanStable = {transform, count: old?.transform === transform ? old.count + 1 : 0};
        return window.__mapPanStable.count >= 5;
    }''')
    diagnostic = page.evaluate('''() => ({...window.__mapDragDiagnostic,
        finalTransform: document.querySelector('[aria-label="独立地图工作区"] .leaflet-map-pane').style.transform})''')
    (output / 'drag-diagnostics.json').write_text(json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding='utf-8')
    assert diagnostic['finalTransform'] != diagnostic['initialTransform'], ('drag did not move the real map pane', diagnostic)
    page.screenshot(path=str(output / '03-local-map-desktop-canvas.png'), full_page=True)
    workspace.get_by_label('地图引用范围', exact=True).select_option('viewport')
    with page.expect_response(lambda response: response.request.method == 'POST' and urlparse(response.url).path == f'/api/map-packets/{sid}') as response:
        workspace.get_by_role('button', name='从地图发送到对话', exact=True).click()
    panned = response.value.json()
    assert response.value.status == 200
    before = request(page, f'/api/map-packets/{sid}/{panned["reference"]["packet_id"]}?sha256={panned["reference"]["sha256"]}')['data']['snapshot']['viewport']
    assert before['center'] != [110, 35]
    select_session(page, other)
    select_session(page, sid)
    page.locator('[data-platform-open="map"]').click()
    open_map_inputs(page)
    workspace.get_by_label('地图引用范围', exact=True).wait_for()
    with page.expect_response(lambda response: response.request.method == 'POST' and urlparse(response.url).path == f'/api/map-packets/{sid}') as response:
        workspace.get_by_role('button', name='从地图发送到对话', exact=True).click()
    restored = response.value.json()
    assert response.value.status == 200
    after = request(page, f'/api/map-packets/{sid}/{restored["reference"]["packet_id"]}?sha256={restored["reference"]["sha256"]}')['data']['snapshot']['viewport']
    assert after == before, ('old focus replayed after session navigation', before, after)
    checks.append('consumed_coordinate_focus_does_not_overwrite_later_pan_on_remount')
    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='会话', exact=True).click()
    page.locator('[data-platform-open="map"]').click()
    expect(page.get_by_role('region', name='独立地图工作区')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    page.screenshot(path=str(output / '02-local-map-mobile.png'), full_page=True)
    checks.append('mobile_sidebar_opens_map_and_preserves_session_draft')
    page.set_viewport_size({'width': 1440, 'height': 1000})
    expect(page.locator(f'[data-session-id="{sid}"]')).to_have_attribute('aria-current', 'page')
