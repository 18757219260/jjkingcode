"""Real native publication and browser preview tabs; all input is synthetic."""
from __future__ import annotations

import hashlib
import json
import shlex
import sys
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, expect

from browser_modern_acceptance import new_conversation, open_result, open_upload_queue, request, wait_run

FILES = ["chart.viz", "map.viz", "sample.csv", "book.xlsx", "pages.pdf", "notes.md", "plain.json",
         "report.html", "report2.txt", "report3.txt", "report4.txt", "report5.txt"]
POINT = {"type": "Feature", "properties": {"name": "SOURCE_VIZ_FACT", "literal": "<img src=x onerror=bad()>"},
         "geometry": {"type": "Point", "coordinates": [120, 30]}}
_rounds = {}

SCRIPT = '''from pathlib import Path
import json
from pypdf import PdfWriter
from openpyxl import Workbook
from PIL import Image
point = POINT_VALUE
Path('points.geojson').write_text(json.dumps(point), encoding='utf-8')
Image.new('L', (2, 2), 4).save('tiny.tif')
chart = {'kind':'viz.chart','version':1,'payload':{'type':'chart','chart_type':'line','title':'离线通用图表，不是实测',
    'x':[1,2,3],'series':[{'name':'A','values':[7,8,9]},{'name':'B','values':[8,9,10]}]}}
Path('chart.viz').write_text(json.dumps(chart), encoding='utf-8')
map_spec = {'kind':'viz.gis.map','version':1,'payload':{'title':'离线地图样例，不是实测','basemap':{'provider':'osm'},
    'layers':[{'id':'points','type':'vector','title':'样例点','source':{'type':'file','file_path':'points.geojson'},'popup_fields':['name','literal']},
    {'id':'boundary','type':'vector','title':'样例边界','source':{'type':'inline','data':{'type':'Polygon','coordinates':[[[119.999,29.999],[120.002,29.999],[120.002,30.002],[119.999,29.999]]]}},'style':{'color':'#eb6834','fill_color':'#eb6834'}},
    {'id':'raster','type':'raster','title':'无CRS的TIFF','source':{'type':'file','file_path':'tiny.tif'},'rendering':{'mode':'singleband','band':1,'range':[0,10],'palette':'viridis','unit':'synthetic'}},
    {'id':'provider','type':'xyz','title':'未配置的可信来源','provider_id':'fixture-provider'}],
    'annotations':[{'id':'note','label':'标注字面量 <script>not executable</script>','geometry':{'type':'Point','coordinates':[120.001,30.001]}}]}}
Path('map.viz').write_text(json.dumps(map_spec), encoding='utf-8')
Path('sample.csv').write_text('row,value\\n' + ''.join(f'{i},{i+1}\\n' for i in range(200)), encoding='utf-8')
workbook = Workbook(); workbook.active.title = 'first'; workbook.active.append(['input','formula']); workbook.active.append([7,'=A2+1'])
workbook.create_sheet('second').append(['sheet_two']); workbook.save('book.xlsx'); workbook.close()
pdf = PdfWriter(); pdf.add_blank_page(width=200,height=200); pdf.add_blank_page(width=200,height=200); pdf.write('pages.pdf')
Path('notes.md').write_text('# Markdown本地预览\\n\\n**可编辑源文件，发布快照不可变**', encoding='utf-8')
Path('plain.json').write_text(json.dumps({'ordinary':'JSON不是地图'}), encoding='utf-8')
Path('report.html').write_text('<h1>安全静态报告</h1><script>window.__previewXss=1</script>', encoding='utf-8')
for i in range(2,6): Path(f'report{i}.txt').write_text(f'fixture report {i}', encoding='utf-8')
print('synthetic preview inputs generated', flush=True)
'''.replace('POINT_VALUE', repr(POINT))


def preview_stream(model, system, messages, tool_schemas, config):
    from jjkingcode.core import agent
    rid = config["_web_run_id"]
    step = _rounds.get(rid, 0) + 1
    _rounds[rid] = step
    if step == 1:
        calls = [{"id": "preview-write", "name": "Bash", "input": {"command": shlex.join([sys.executable, "-c", SCRIPT]), "timeout": 20}}]
    elif 2 <= step <= 5:
        names = FILES[(step - 2) * 3:(step - 1) * 3]
        calls = [{"id": f"preview-publish-{name}", "name": "PublishArtifact", "input": {"file_path": name}} for name in names]
    elif step == 6:
        code = "from pathlib import Path; Path('points.geojson').write_text('CHANGED_WORK_FILE', encoding='utf-8'); print('changed only the mutable working source', flush=True)"
        calls = [{"id": "preview-change-source", "name": "Bash", "input": {"command": shlex.join([sys.executable, "-c", code]), "timeout": 10}}]
    else:
        text = "已用原生执行器生成并发布通用预览样例；都是合成数据，不代表实测或预测。"
        yield agent.TextChunk(text)
        yield agent.AssistantTurn(text=text, tool_calls=[], in_tokens=1, out_tokens=1)
        return
    yield agent.AssistantTurn(text="", tool_calls=calls, in_tokens=1, out_tokens=1)


_raster_rounds = {}
RASTER_SCRIPT = '''from pathlib import Path
import json
import numpy as np
import rasterio
from rasterio.transform import from_origin
values = np.full((4, 4), 7, dtype=np.uint16)
with rasterio.open('synthetic-raster.tif', 'w', driver='GTiff', width=4, height=4, count=1,
                   dtype='uint16', crs='EPSG:4326', transform=from_origin(120.04, 31.04, 0.01, 0.01)) as dataset:
    dataset.write(values, 1)
    dataset.scales = (2.0,)
    dataset.offsets = (1.0,)
    dataset.set_band_unit(1, 'synthetic-unit')
raster_spec = {'kind':'viz.gis.map','version':1,'payload':{'title':'纯栅格初始范围验收','basemap':{'provider':'osm'},
    'layers':[{'id':'synthetic-raster','type':'raster','title':'合成栅格','source':{'type':'file','file_path':'synthetic-raster.tif'},
    'rendering':{'mode':'singleband','band':1,'range':[0,10],'palette':'viridis','unit':'synthetic-unit'}}]}}
Path('synthetic-raster.viz').write_text(json.dumps(raster_spec), encoding='utf-8')
print('created synthetic EPSG:4326 GeoTIFF and pure raster viz in the session workspace', flush=True)
'''


def raster_stream(model, system, messages, tool_schemas, config):
    from jjkingcode.core import agent
    rid = config["_web_run_id"]
    step = _raster_rounds.get(rid, 0) + 1
    _raster_rounds[rid] = step
    if step == 1:
        calls = [{"id": "raster-create", "name": "Bash", "input": {
            "command": shlex.join([sys.executable, "-c", RASTER_SCRIPT]), "timeout": 30}}]
        yield agent.AssistantTurn(text="", tool_calls=calls, in_tokens=1, out_tokens=1)
    elif step == 2:
        calls = [
            {"id": "raster-publish", "name": "PublishArtifact", "input": {"file_path": "synthetic-raster.tif"}},
            {"id": "raster-viz-publish", "name": "PublishArtifact", "input": {"file_path": "synthetic-raster.viz"}},
        ]
        yield agent.AssistantTurn(text="", tool_calls=calls, in_tokens=1, out_tokens=1)
    else:
        text = "已在本地会话工作区生成并发布合成GeoTIFF，数据仅用于离线验收。"
        yield agent.TextChunk(text)
        yield agent.AssistantTurn(text=text, tool_calls=[], in_tokens=1, out_tokens=1)


def preview_checks(page, output, checks):
    sid = new_conversation(page)
    page.locator('#prompt-input').fill('生成通用预览验收样例，不调用外部数据或模型')
    page.locator('#send-btn').click()
    run = wait_run(page, sid)
    artifacts = request(page, f'/api/artifacts?run_id={run["id"]}')['data']['artifacts']
    assert len(artifacts) == len(FILES)
    by_name = {item['filename']: item for item in artifacts}
    checks.append('real_native_bash_generated_twelve_outputs_and_two_frozen_dependencies')

    open_result(page, 'chart.viz')
    chart = page.locator('[data-library="echarts"]')
    chart.locator('canvas').first.wait_for()
    chart.get_by_role('button', name='数值表', exact=True).click()
    chart.get_by_role('checkbox', name='A', exact=True).uncheck()
    chart.get_by_label('图表主题', exact=True).click()
    page.get_by_role('option', name='深色', exact=True).click()
    open_result(page, 'sample.csv')
    panel = page.get_by_label('工件预览', exact=True)
    panel.get_by_role('button', name='下一页', exact=True).click()
    panel.get_by_text('101–200 / 200 行', exact=True).wait_for()
    page.get_by_role('tab', name='chart.viz', exact=True).click()
    expect(chart.get_by_role('checkbox', name='A', exact=True)).not_to_be_checked()
    expect(chart).to_have_attribute('data-mode', 'dark')
    expect(chart.get_by_role('columnheader', name='B', exact=True)).to_be_visible()
    page.get_by_role('tab', name='sample.csv', exact=True).click()
    panel.get_by_text('101–200 / 200 行', exact=True).wait_for()
    page.get_by_role('button', name='全屏预览', exact=True).click()
    fullscreen = page.get_by_role('dialog', name='结果全屏预览', exact=True)
    fullscreen.get_by_text('101–200 / 200 行', exact=True).wait_for()
    assert page.get_by_label('工件预览', exact=True).count() == 1
    page.get_by_role('button', name='退出预览全屏', exact=True).click()
    checks.extend(['preview_tabs_restore_chart_preferences_and_table_page', 'fullscreen_has_one_active_viewer_and_restores_state'])

    open_result(page, 'map.viz')
    page.locator('[data-library="leaflet"]').wait_for()
    page.locator('[data-library="leaflet"] summary').filter(has_text='要素表').click()
    page.get_by_text('标注字面量 <script>not executable</script>', exact=False).first.wait_for()
    assert page.locator('[aria-label="声明式可视化"] script').count() == 0
    page.get_by_role('checkbox', name='显示图层：样例边界', exact=True).uncheck()
    opacity = page.get_by_role('slider', name='图层不透明度：points', exact=True)
    opacity.focus(); opacity.press('ArrowLeft')
    expect(opacity).to_have_value('0.95')
    page.get_by_role('tab', name='sample.csv', exact=True).click()
    page.get_by_role('tab', name='map.viz', exact=True).click()
    expect(page.get_by_role('checkbox', name='显示图层：样例边界', exact=True)).not_to_be_checked()
    expect(page.get_by_role('slider', name='图层不透明度：points', exact=True)).to_have_value('0.95')
    manifest = request(page, f'/api/artifacts/{by_name["map.viz"]["id"]}/manifest')['data']
    point_resource = next(item for item in manifest['resources'] if item['filename'] == 'points.geojson')
    assert point_resource['sha256'] == hashlib.sha256(json.dumps(POINT).encode()).hexdigest()
    frozen = request(page, f'/api/artifacts/{by_name["map.viz"]["id"]}/resources/{point_resource["asset_id"]}/preview?sha256={point_resource["sha256"]}')['data']
    assert frozen['data'] == POINT
    assert 'file_path' not in json.dumps(manifest) and '_storage' not in json.dumps(manifest)
    page.get_by_text('该数据没有CRS；地图服务不会猜坐标系或自动定位。', exact=True).wait_for()
    raster = page.get_by_role('checkbox', name='显示图层：无CRS的TIFF', exact=True)
    expect(raster).to_be_enabled()
    raster.uncheck()
    expect(raster).not_to_be_checked()
    raster.check()
    expect(page.get_by_role('slider', name='图层不透明度：raster', exact=True)).to_be_enabled()
    page.get_by_text('可信provider fixture-provider 尚未接入', exact=False).wait_for()
    checks.extend(['viz_map_layers_styles_and_annotation_text_are_real_leaflet', 'layer_state_survives_unmount', 'source_edit_does_not_modify_frozen_resource', 'raster_and_online_provider_states_are_honest_without_network'])
    page.screenshot(path=str(output / '01-preview-map-and-tabs.png'), full_page=True)
    page.get_by_label('GeoJSON结果地图', exact=True).scroll_into_view_if_needed()
    page.screenshot(path=str(output / '03-preview-leaflet-canvas.png'), full_page=True)

    open_result(page, 'book.xlsx')
    panel.get_by_text('[公式未计算] =A2+1', exact=True).wait_for()
    page.get_by_label('选择工作表', exact=True).select_option('second')
    panel.get_by_text('sheet_two', exact=True).wait_for()
    open_result(page, 'pages.pdf')
    panel.get_by_text('此页没有可提取文字', exact=False).wait_for()
    panel.get_by_role('button', name='下一页', exact=True).click()
    panel.get_by_text('第2 / 2页', exact=True).wait_for()
    open_result(page, 'plain.json')
    expect(page.locator('[data-library="leaflet"]')).to_have_count(0)
    panel.get_by_text('JSON不是地图', exact=False).wait_for()
    checks.extend(['xlsx_sheet_selection_and_formula_literal', 'pdf_page_text_and_explicit_needs_ocr', 'ordinary_json_is_not_interpreted_as_map'])

    for filename in FILES[:10]:
        open_result(page, filename)
    expect(page.locator('[data-preview-tab]')).to_have_count(10)
    page.get_by_role('button', name='打开结果：report4.txt', exact=True).click()
    page.get_by_text('最多打开10个预览标签', exact=False).wait_for()
    expect(page.locator('[data-preview-tab]')).to_have_count(10)
    page.get_by_role('button', name='关闭预览：report3.txt', exact=True).click()
    expect(page.locator('[data-preview-tab]')).to_have_count(9)
    checks.append('ten_tab_limit_rejects_eleventh_without_eviction_and_close_releases_slot')

    with page.expect_file_chooser() as chooser:
        page.locator('#media-file-btn').click()
    chooser.value.set_files({'name': 'upload.csv', 'mimeType': 'text/csv', 'buffer': b'name,value\nupload,7\n'})
    expect(open_upload_queue(page).locator('[data-upload-id]').filter(has=page.get_by_text('upload.csv', exact=True))).to_have_attribute('data-upload-phase', 'completed')
    page.get_by_role('button', name='浏览已有文件', exact=True).click()
    browser = page.get_by_role('dialog', name='会话与上传文件', exact=True)
    browser.get_by_role('tab', name='本人上传池', exact=True).click()
    browser.locator('[data-session-file-path]').filter(has=page.get_by_text('upload.csv', exact=True)).click()
    browser.get_by_role('button', name='在预览标签中打开', exact=True).click()
    panel.get_by_role('cell', name='upload', exact=True).wait_for()
    assert len(request(page, f'/api/runs?session_id={sid}')['data']['runs']) == 1
    checks.append('uploaded_data_opens_typed_preview_without_publishing_or_starting_agent')

    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('tab', name='map.viz', exact=True).click()
    page.get_by_role('button', name='全屏预览', exact=True).click()
    dialog = page.get_by_role('dialog', name='结果全屏预览', exact=True)
    dialog.evaluate('''async element => {
        await Promise.all(element.getAnimations({subtree:true}).filter(animation =>
            Number.isFinite(animation.effect?.getComputedTiming().endTime)).map(animation => animation.finished.catch(() => {})));
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }''')
    page.wait_for_function('''element => {
        const rect = element.getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth && element.scrollWidth <= element.clientWidth + 1;
    }''', arg=dialog.element_handle())
    page.screenshot(path=str(output / '02-preview-mobile-fullscreen.png'), full_page=True)
    page.get_by_role('button', name='退出预览全屏', exact=True).click()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    checks.append('mobile_tabs_fullscreen_bounds_and_no_duplicate_viewer')
    page.set_viewport_size({'width': 1440, 'height': 1000})
    expect(page.locator(f'[data-session-id="{sid}"]')).to_have_attribute('aria-current', 'page')


def raster_checks(page, output, checks):
    sid = new_conversation(page)
    page.locator('#prompt-input').fill('在本地工作区生成并发布合成GeoTIFF供浏览器栅格验收')
    page.locator('#send-btn').click()
    run = wait_run(page, sid)
    assert run['status'] == 'completed'
    artifacts = request(page, f'/api/artifacts?run_id={run["id"]}')['data']['artifacts']
    assert len(artifacts) == 2
    by_name = {item['filename']: item for item in artifacts}
    artifact = by_name['synthetic-raster.tif']
    viz_artifact = by_name['synthetic-raster.viz']
    assert artifact['kind'] == 'raster' and viz_artifact['kind'] == 'viz'
    checks.append('real_workspace_rasterio_creation_and_native_publish_of_tiff_and_pure_raster_viz')

    tile_requests = []
    tile_responses = []
    tile_failures = []
    point_responses = []
    page.on('request', lambda req: tile_requests.append({'method': req.method, 'url': req.url})
            if '/raster-tiles/' in urlparse(req.url).path else None)
    page.on('requestfailed', lambda req: tile_failures.append({
        'method': req.method, 'url': req.url, 'failure': req.failure
    }) if '/raster-tiles/' in urlparse(req.url).path else None)
    page.on('response', lambda response: tile_responses.append(response)
            if '/raster-tiles/' in urlparse(response.url).path else None)
    page.on('response', lambda response: point_responses.append(response)
            if '/raster-point' in urlparse(response.url).path else None)
    open_result(page, 'synthetic-raster.tif')
    viewer = page.get_by_label('GeoTIFF地图预览', exact=True)
    viewer.locator('[data-library="leaflet"]').wait_for()
    page.wait_for_function("""() => [...document.querySelectorAll('.leaflet-tile-pane img')]
      .some(image => image.complete && image.naturalWidth === 256 && image.naturalHeight === 256)""")
    tile = next((response for response in tile_responses if response.status == 200), None)
    assert tile is not None, [(response.status, response.url) for response in tile_responses]
    assert tile.headers.get('content-type', '').startswith('image/png')
    png = tile.body()
    assert png.startswith(b'\x89PNG\r\n\x1a\n') and len(png) > 100
    assert '/api/artifacts/' + artifact['id'] + '/raster-tiles/' in urlparse(tile.url).path
    checks.append('leaflet_retrieved_real_same_origin_raster_png_tile')

    map_canvas = viewer.locator('.leaflet-container')
    box = map_canvas.bounding_box()
    assert box and box['width'] > 0 and box['height'] > 0
    map_canvas.click(position={'x': box['width'] / 2, 'y': box['height'] / 2})
    result = viewer.get_by_label('栅格像元查询结果', exact=True)
    result.get_by_role('cell', name='7', exact=True).wait_for()
    result.get_by_role('cell', name='15', exact=True).wait_for()
    point = next((response for response in point_responses if response.status == 200), None)
    assert point is not None, [(response.status, response.url) for response in point_responses]
    payload = point.json()
    assert payload['inside'] is True and payload['bands'][0]['raw_value'] == 7
    assert payload['bands'][0]['physical_value'] == 15
    assert payload['bands'][0]['unit'] == 'synthetic-unit'
    assert '/api/artifacts/' + artifact['id'] + '/raster-point' == urlparse(point.url).path
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'][0]['status'] == 'completed'
    checks.append('leaflet_click_used_real_point_api_and_displayed_raw_physical_values')
    page.screenshot(path=str(output / '01-raster-viewer.png'), full_page=True)

    previous_tile_count = len(tile_responses)
    refresh_request_start = len(tile_requests)
    refresh_response_start = len(tile_responses)
    refresh_failure_start = len(tile_failures)
    old_layer_handles = viewer.locator('.leaflet-layer').element_handles()
    old_image_handles = viewer.locator('.leaflet-layer img').element_handles()

    def refresh_dom_snapshot():
        return page.evaluate("""() => {
          const layers = [...document.querySelectorAll('.leaflet-layer')];
          const images = [...document.querySelectorAll('.leaflet-layer img')];
          const results = [...document.querySelectorAll('[aria-label=\"栅格像元查询结果\"]')];
          return {
            leaflet_layer_count: layers.length,
            leaflet_layer_image_count: images.length,
            leaflet_layer_images: images.map(image => ({
              src: image.currentSrc || image.src, complete: image.complete,
              naturalWidth: image.naturalWidth, naturalHeight: image.naturalHeight
            })),
            canvases: [...document.querySelectorAll('.leaflet-container')].map(canvas => {
              const rect = canvas.getBoundingClientRect();
              return {width: rect.width, height: rect.height, clientWidth: canvas.clientWidth, clientHeight: canvas.clientHeight};
            }),
            point_query_result_present: results.length > 0,
            point_query_result_text: results.map(result => result.innerText)
          };
        }""")

    def write_refresh_diagnostics(failure=None):
        diagnostics = {
            'failure_reason': failure,
            'before': before_refresh,
            'after': refresh_dom_snapshot(),
            'old_leaflet_layer_handles_connected': [
                handle.evaluate('(element) => element.isConnected') for handle in old_layer_handles
            ],
            'old_leaflet_image_handles_connected': [
                handle.evaluate('(element) => element.isConnected') for handle in old_image_handles
            ],
            'refresh_tile_requests': tile_requests[refresh_request_start:],
            'refresh_tile_responses': [
                {'status': response.status, 'url': response.url, 'method': response.request.method}
                for response in tile_responses[refresh_response_start:]
            ],
            'refresh_tile_request_failures': tile_failures[refresh_failure_start:]
        }
        (output / 'refresh-diagnostics.json').write_text(
            json.dumps(diagnostics, ensure_ascii=False, indent=2), encoding='utf-8'
        )

    before_refresh = refresh_dom_snapshot()
    try:
        with page.expect_response(lambda response: response.status == 200 and
                                  f'/api/artifacts/{artifact["id"]}/raster-tiles/' in urlparse(response.url).path) as refresh_response:
            viewer.get_by_role('button', name='刷新图层', exact=True).click()
    except PlaywrightTimeoutError as exc:
        write_refresh_diagnostics(str(exc))
        raise
    write_refresh_diagnostics()
    refreshed = refresh_response.value
    assert refreshed.status == 200 and f'/api/artifacts/{artifact["id"]}/raster-tiles/' in urlparse(refreshed.url).path
    assert len(tile_responses) > previous_tile_count
    checks.append('refresh_layer_requested_a_new_same_source_raster_tile')

    viz_manifest = request(page, f'/api/artifacts/{viz_artifact["id"]}/manifest')['data']
    viz_resource = next(item for item in viz_manifest['resources'] if item['filename'] == 'synthetic-raster.tif')
    viz_resource_id, viz_resource_sha = viz_resource['asset_id'], viz_resource['sha256']
    viz_tiles_before = len(tile_responses)
    open_result(page, 'synthetic-raster.viz')
    viz_scope = page.get_by_label('声明式可视化', exact=True)
    viz_scope.wait_for()
    viz_map = viz_scope.locator('[data-library="leaflet"]')
    viz_map.wait_for()
    page.wait_for_function("""() => [...document.querySelectorAll('.leaflet-tile-pane img')]
      .some(image => image.complete && image.naturalWidth === 256 && image.naturalHeight === 256)""")
    resource_tile_prefix = f'/api/artifacts/{viz_artifact["id"]}/resources/{viz_resource_id}/raster-tiles/'
    viz_tile = next((response for response in tile_responses[viz_tiles_before:]
                     if response.status == 200 and resource_tile_prefix in urlparse(response.url).path), None)
    assert viz_tile is not None, [(response.status, response.url) for response in tile_responses]
    assert f'sha256={viz_resource_sha}' in viz_tile.url
    viz_canvas = viz_map.locator('.leaflet-container')
    viz_box = viz_canvas.bounding_box()
    assert viz_box and viz_box['width'] > 0 and viz_box['height'] > 0
    resource_point_path = f'/api/artifacts/{viz_artifact["id"]}/resources/{viz_resource_id}/raster-point'
    with page.expect_response(lambda response: response.status == 200 and
                              urlparse(response.url).path == resource_point_path):
        viz_canvas.click(position={'x': viz_box['width'] / 2, 'y': viz_box['height'] / 2})
    viz_result = viz_scope.get_by_label('栅格像元查询结果', exact=True)
    viz_result.get_by_role('cell', name='7', exact=True).wait_for()
    viz_result.get_by_role('cell', name='15', exact=True).wait_for()
    viz_point = next(response for response in point_responses if response.status == 200 and
                     urlparse(response.url).path == resource_point_path)
    viz_payload = viz_point.json()
    assert viz_payload['inside'] is True and viz_payload['bands'][0]['raw_value'] == 7
    assert viz_payload['bands'][0]['physical_value'] == 15
    assert viz_payload['sha256'] == viz_resource_sha
    checks.append('pure_raster_viz_initial_fit_center_click_returns_real_raw_and_physical_values')
    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='工作台', exact=True).click()
    expect(viz_scope).to_be_visible()
    expect(viz_map).to_be_visible()
    page.screenshot(path=str(output / '02-raster-mobile.png'), full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    page.set_viewport_size({'width': 1440, 'height': 1000})
