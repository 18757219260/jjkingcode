"""Real GIS UI/proxy/cache with only upstream tile bytes replaced offline."""
import json
import struct
import threading
import zlib

from playwright.sync_api import expect
from browser_modern_acceptance import new_conversation, open_basemap_controls, open_map_inputs, request


def configure_offline_gis(home):
    from jjkingcode.common.media import MediaError
    from jjkingcode.web import gis_service
    from jjkingcode.web.map_search import MapSearchService
    original = gis_service.GisService
    lock, calls = threading.Lock(), []
    def chunk(name, value):
        return struct.pack('>I', len(value)) + name + value + struct.pack('>I', zlib.crc32(name + value) & 0xffffffff)
    # An unmistakably synthetic grid, never downloaded imagery or a fake real-world map.
    rows = b''.join(b'\0' + bytes(value for x in range(256) for value in ([175] * 3 if x % 32 == 0 or y % 32 == 0 else [238] * 3)) for y in range(256))
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 256, 256, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')
    def transport(job):
        with lock:
            calls.append({name: job[name] for name in ('provider', 'layer', 'z', 'x', 'y')})
            if len(calls) > 2000:
                raise AssertionError('unbounded fixture tile fetches')
            scratch = home / 'gis-upstream.tmp'
            scratch.write_text(json.dumps(calls), encoding='utf-8')
            scratch.replace(home / 'gis-upstream.json')
        if (home / 'gis-rate.flag').exists():
            raise MediaError('离线上游限流；请手动重试，不会自动换源。', code='gis_upstream_rate', status=429, details={'retry_after': 30})
        return png, 'image/png', {'cache-control': 'max-age=604800'}
    def search_transport(job):
        previous = json.loads((home / 'gis-search.json').read_text()) if (home / 'gis-search.json').exists() else []
        previous.append(job)
        (home / 'gis-search.json').write_text(json.dumps(previous), encoding='utf-8')
        data = [{'display_name': '<img src=x onerror=alert(1)>合成公开地点', 'lat': '32.1', 'lon': '118.5'}]
        return json.dumps(data).encode(), 'application/json', {'cache-control': 'max-age=3600'}
    def amap_transport(job):
        (home / 'amap-proxy.json').write_text(json.dumps([job]), encoding='utf-8')
        return b'{"status":"1","data":{"fixture":true}}', 'application/json', {}
    def service(*args, **kwargs):
        kwargs['transport'] = transport
        kwargs['amap_transport'] = amap_transport
        kwargs['search'] = MapSearchService(transport=search_transport, host='nominatim.openstreetmap.org')
        return original(*args, **kwargs)
    gis_service.GisService = service


def location_checks(page, workspace, output, home, checks):
    workspace.get_by_role('button', name='地址搜索', exact=True).click()
    controls = workspace.get_by_label('地点搜索与设备定位', exact=True)
    query = controls.get_by_label('搜索地名', exact=True)
    expect(query).not_to_be_visible()
    controls.get_by_text('地点搜索与设备定位（均须主动操作）', exact=True).click()
    controls.get_by_text('请求对象：nominatim.openstreetmap.org', exact=False).wait_for()
    assert not (home / 'gis-search.json').exists()
    query.fill('合成公开地点')
    controls.get_by_label('地名服务联系信息', exact=True).fill('https://example.invalid/offline-gis-contact')
    expect(controls.get_by_role('button', name='提交地名搜索', exact=True)).to_be_disabled()
    assert not (home / 'gis-search.json').exists()
    controls.get_by_role('checkbox', name='我同意将手动提交的地名', exact=False).check()
    controls.get_by_role('checkbox', name='我已核对搜索服务规则', exact=False).check()
    with page.expect_response(lambda value: '/api/map-search/' in value.url and value.request.method == 'POST') as response:
        controls.get_by_role('button', name='提交地名搜索', exact=True).click()
    assert response.value.status == 200
    controls.get_by_text('<img src=x onerror=alert(1)>合成公开地点', exact=True).wait_for()
    assert controls.locator('img').count() == 0
    expect(controls.get_by_text('最近定位来源：', exact=False)).not_to_be_visible()
    submitted = json.loads((home / 'gis-search.json').read_text())
    assert len(submitted) == 1 and set(submitted[0]) == {'kind', 'host', 'query', 'contact'}
    controls.get_by_role('button', name='定位到结果 1', exact=True).click()
    controls.get_by_text('最近定位来源：地名搜索', exact=False).wait_for()
    checks.append('explicit_search_no_autocomplete_no_viewport_literal_results_and_manual_focus')
    with page.expect_response(lambda value: '/api/map-search/' in value.url and value.request.method == 'POST') as response:
        controls.get_by_role('button', name='提交地名搜索', exact=True).click()
    assert response.value.json()['cached'] and len(json.loads((home / 'gis-search.json').read_text())) == 1
    checks.append('search_repeated_explicit_submit_uses_private_session_cache')
    page.context.set_geolocation({'latitude': 32.2, 'longitude': 118.6, 'accuracy': 25})
    page.context.grant_permissions(['geolocation'])
    expect(controls.get_by_role('button', name='请求设备位置', exact=True)).to_be_disabled()
    controls.get_by_role('checkbox', name='我同意主动请求浏览器定位', exact=False).check()
    controls.get_by_role('button', name='请求设备位置', exact=True).click()
    controls.get_by_label('设备位置核对', exact=True).wait_for()
    controls.get_by_text('最近定位来源：地名搜索', exact=False).wait_for()
    controls.get_by_role('button', name='使用此设备位置定位', exact=True).click()
    controls.get_by_text('最近定位来源：浏览器设备定位', exact=False).wait_for()
    workspace.get_by_label('地图引用范围', exact=True).select_option('viewport')
    selection = workspace.get_by_label('地图范围选择', exact=True)
    selection.get_by_text('核对将引用的内容', exact=True).click()
    page.wait_for_function("[...document.querySelectorAll('pre')].some(p => {try {const v=JSON.parse(p.textContent);return v.kind==='map-context' && v.origin.accuracy_m===25 && Math.abs(v.viewport.center[0]-118.6)<0.000001 && Math.abs(v.viewport.center[1]-32.2)<0.000001;} catch{return false;}})")
    snapshot = json.loads(selection.locator('pre').text_content())
    assert snapshot['origin']['approximate'] and snapshot['features']['features'] == []
    controls.scroll_into_view_if_needed()
    page.screenshot(path=str(output / '04-search-device-location.png'), full_page=True)
    checks.append('mock_browser_device_permission_preview_accuracy_manual_focus_and_snapshot')
    page.evaluate("Object.defineProperty(navigator,'geolocation',{configurable:true,value:{getCurrentPosition:(_success,failure)=>failure({code:1})}})")
    controls.get_by_role('button', name='请求设备位置', exact=True).click()
    controls.get_by_text('设备定位权限被拒绝；不会重试或更换定位方式。', exact=True).wait_for()
    assert len(json.loads((home / 'gis-search.json').read_text())) == 1
    checks.append('mock_device_denial_does_not_fallback_to_search')
    controls.get_by_text('地点搜索与设备定位（均须主动操作）', exact=True).click()


def gis_checks(page, output, home, checks):
    sid = new_conversation(page)
    paths = []
    page.on('request', lambda value: paths.append(value.url) if '/api/map-tiles/' in value.url else None)
    calls = lambda: json.loads((home / 'gis-upstream.json').read_text(encoding='utf-8')) if (home / 'gis-upstream.json').exists() else []
    page.locator('[data-platform-open="map"]').click()
    workspace = page.get_by_label('独立地图工作区', exact=True)
    open_map_inputs(page)
    workspace.get_by_role('button', name='底图切换', exact=True).click()
    controls = workspace.get_by_label('在线底图配置', exact=True)
    source = controls.get_by_label('底图来源', exact=True)
    source.wait_for(state='attached')
    expect(source).not_to_be_visible()
    controls.get_by_text('配置来源与联网授权', exact=True).click()
    source.wait_for()
    assert len(source.locator('option').all()) == 6 and calls() == [] and paths == []
    expect(controls.get_by_role('button', name='启用此底图／手动重试', exact=True)).to_be_disabled()
    checks.append('six_sources_registry_does_not_authorize_or_fetch_on_open')
    location_checks(page, workspace, output, home, checks)
    open_basemap_controls(page)
    from modern_amap_checks import amap_checks
    amap_checks(page, workspace, output, home, checks)

    source.select_option('osm')
    controls.get_by_label('地图服务联系信息', exact=True).fill('https://example.invalid/offline-gis-contact')
    controls.get_by_role('checkbox', name='我同意将当前视口', exact=False).check()
    controls.get_by_role('checkbox', name='我已核对当前使用资格', exact=False).check()
    controls.get_by_role('button', name='启用此底图／手动重试', exact=True).click()
    canvas = workspace.get_by_label('GeoJSON结果地图', exact=True)
    expect(canvas.locator('img.leaflet-tile-loaded').first).to_be_visible()
    page.wait_for_function("document.querySelectorAll('.leaflet-tile').length > 0 && [...document.querySelectorAll('.leaflet-tile')].every(image => image.classList.contains('leaflet-tile-loaded'))")
    expect(canvas.locator('.leaflet-control-attribution')).to_contain_text('OpenStreetMap contributors')
    assert calls() and all(value['provider'] == 'osm' for value in calls())
    page.screenshot(path=str(output / '01-offline-upstream-osm-proxy.png'), full_page=True)
    canvas.scroll_into_view_if_needed()
    page.screenshot(path=str(output / '03-synthetic-tiles-canvas.png'), full_page=True)
    checks.append('explicit_consent_real_leaflet_png_decode_proxy_cache_and_attribution')

    source.select_option('tianditu-vector')
    secret = 'SYNTHETIC_ONLY_TDT_KEY_12345'
    controls.get_by_label('地图专用Key', exact=True).fill(secret)
    controls.get_by_role('button', name='保存配置（不联网）', exact=True).click()
    expect(controls.get_by_label('地图专用Key', exact=True)).to_have_value('')
    assert not any(value['provider'].startswith('tianditu') for value in calls())
    controls.get_by_role('checkbox', name='我同意将当前视口', exact=False).check()
    controls.get_by_role('checkbox', name='我已核对当前使用资格', exact=False).check()
    with page.expect_response(lambda response: '/api/map-tiles/' in response.url and '/tianditu-vector/' in response.url) as response:
        controls.get_by_role('button', name='启用此底图／手动重试', exact=True).click()
    assert response.value.status == 200
    expect(canvas.locator('.leaflet-control-attribution')).to_contain_text('天地图')
    page.wait_for_function("document.querySelectorAll('.leaflet-tile').length > 0 && [...document.querySelectorAll('.leaflet-tile')].every(image => image.classList.contains('leaflet-tile-loaded'))")
    assert {value['layer'] for value in calls() if value['provider'] == 'tianditu-vector'} == {'vec_w', 'cva_w'}
    assert secret not in page.content() and not any(secret in path for path in paths)
    status = request(page, f'/api/map-providers/{sid}')['data']
    selected = next(item for item in status['providers'] if item['provider'] == 'tianditu-vector')
    assert selected['enabled'] and selected['key_configured'] and secret not in json.dumps(status)
    checks.extend(['key_saved_backend_only_and_not_in_tile_urls_or_dom', 'tianditu_base_and_annotation_layers_use_registered_proxy'])
    controls.get_by_role('button', name='关闭此来源并清除凭据', exact=True).click()
    controls.get_by_text('当前显示：无底图（仅本地矢量）', exact=True).wait_for()
    before = len(calls())
    revoked = request(page, f'/api/map-tiles/{sid}/tianditu-vector/{selected["revision"]}/vec_w/1/0/0', allow_error=True)
    assert revoked['status'] == 403 and len(calls()) == before
    checks.append('disabling_source_revokes_old_revision_without_falling_back')

    source.select_option('amap-vector')
    controls.get_by_text('未配置此来源的独立Key', exact=False).wait_for()
    expect(controls.get_by_role('button', name='启用此底图／手动重试', exact=True)).to_be_disabled()
    assert not any(value['provider'].startswith('amap') for value in calls())
    checks.append('cleared_amap_requires_new_explicit_consent_no_bare_tile_fallback')

    source.select_option('esri-imagery')
    controls.get_by_role('checkbox', name='我同意将当前视口', exact=False).check()
    controls.get_by_role('checkbox', name='我已核对当前使用资格', exact=False).check()
    with page.expect_response(lambda response: '/api/map-tiles/' in response.url and '/esri-imagery/' in response.url) as response:
        controls.get_by_role('button', name='启用此底图／手动重试', exact=True).click()
    assert response.value.status == 200
    expect(canvas.locator('.leaflet-control-attribution')).to_contain_text('Tiles © Esri')
    checks.append('esri_requires_separate_license_and_network_consent')
    # Wait for the two-request queue to finish the initial viewport before injecting a 429.
    page.wait_for_function("document.querySelectorAll('.leaflet-tile-loading').length === 0 && [...document.querySelectorAll('.leaflet-tile')].every(image => image.classList.contains('leaflet-tile-loaded'))")
    (home / 'gis-rate.flag').write_text('synthetic-rate-only', encoding='utf-8')
    workspace.get_by_label('地图定位经度', exact=True).fill('110')
    workspace.get_by_label('地图定位纬度', exact=True).fill('35')
    workspace.get_by_role('button', name='定位坐标', exact=True).click()
    workspace.get_by_text('离线上游限流；请手动重试，不会自动换源。', exact=True).first.wait_for()
    assert calls()[-1]['provider'] == 'esri-imagery'
    checks.append('429_pauses_queue_and_preserves_source_instead_of_auto_retry')
    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='工作台', exact=True).click()
    workspace.get_by_role('button', name='底图切换', exact=True).click()
    controls.get_by_text('配置来源与联网授权', exact=True).wait_for()
    if not controls.locator('details').evaluate('(element) => element.open'):
        controls.get_by_text('配置来源与联网授权', exact=True).click()
    expect(controls.get_by_label('底图来源', exact=True)).to_be_visible()
    controls.get_by_label('底图来源', exact=True).scroll_into_view_if_needed()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    page.screenshot(path=str(output / '02-provider-mobile.png'), full_page=True)
    workspace.get_by_role('button', name='地址搜索', exact=True).click()
    location = workspace.get_by_label('地点搜索与设备定位', exact=True)
    location.get_by_text('地点搜索与设备定位（均须主动操作）', exact=True).click()
    expect(location.get_by_label('搜索地名', exact=True)).to_be_visible()
    location.scroll_into_view_if_needed()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    page.screenshot(path=str(output / '05-search-device-mobile.png'), full_page=True)
    page.set_viewport_size({'width': 1440, 'height': 1000})
    expect(page.locator(f'[data-session-id="{sid}"]')).to_have_attribute('aria-current', 'page')
    checks.append('provider_consent_controls_fit_mobile_without_horizontal_overflow')
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'] == []
    checks.append('basemap_configuration_never_starts_agent_or_changes_chat_history')
