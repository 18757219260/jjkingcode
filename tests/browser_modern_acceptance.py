"""Black-box React/FastAPI acceptance with offline providers and real native tools.

Usage: .venv/bin/python tests/browser_modern_acceptance.py [--scenario platform|workspace|agri|contract|terminal|speech|uploads|files|preview|raster|maps|gis] [--output NEW_DIR]
No window.app compatibility object, CDN, paid model, research algorithm or real user data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen

from browser_agri_acceptance import ROOT, browser_font_environment, isolated_environment


def serve(scenario: str, port: int, home: Path, dist_dir: Path | None = None):
    if scenario == "agri":
        from browser_agri_acceptance import serve as fixture
    elif scenario == "gis":
        from modern_gis_checks import configure_offline_gis
        configure_offline_gis(home)
        from browser_web_contract_acceptance import serve as fixture
        fixture(port, home, dist_dir=dist_dir)
        return
    elif scenario == "maps":
        from browser_web_contract_acceptance import serve as fixture
        from modern_map_checks import maps_stream
        fixture(port, home, stream_provider=maps_stream, dist_dir=dist_dir)
        return
    elif scenario == "preview":
        from browser_web_contract_acceptance import serve as fixture
        from modern_preview_checks import preview_stream
        fixture(port, home, stream_provider=preview_stream, dist_dir=dist_dir)
        return
    elif scenario == "raster":
        from browser_web_contract_acceptance import serve as fixture
        from modern_preview_checks import raster_stream
        fixture(port, home, stream_provider=raster_stream, dist_dir=dist_dir)
        return
    elif scenario == "files":
        from browser_web_contract_acceptance import serve as fixture
        from modern_session_files_checks import file_stream
        fixture(port, home, stream_provider=file_stream, dist_dir=dist_dir)
        return
    elif scenario in {"contract", "terminal"}:
        from browser_web_contract_acceptance import serve as fixture
        fixture(port, home, dist_dir=dist_dir)
        return
    elif scenario in {"speech", "uploads"}:
        if scenario == "speech":
            from modern_speech_checks import configure_offline_speech
            configure_offline_speech(home)
        from browser_web_contract_acceptance import serve as fixture
    else:
        from browser_platform_acceptance import serve as fixture
    fixture(port, home, dist_dir=dist_dir)


def capture_control_frame(payload, frames):
    if not isinstance(payload, str):
        return
    try:
        value = json.loads(payload)
    except ValueError:
        return
    if isinstance(value, dict):
        frames.append(value)


def request(page, path, *, method="GET", body=None, allow_error=False):
    result = page.evaluate("""async ({path,method,body}) => {
      const headers = {'Accept':'application/json'};
      const token = document.cookie.split('; ').find(value => value.startsWith('ccsrf='));
      if (token) headers['X-CSRF-Token'] = decodeURIComponent(token.slice(6));
      if (body !== null) headers['Content-Type'] = 'application/json';
      const response = await fetch(path,{method,headers,credentials:'same-origin',body:body === null ? undefined : JSON.stringify(body)});
      const text = await response.text(); let data;
      try { data = JSON.parse(text); } catch { data = text; }
      return {status:response.status,data};
    }""", {"path": path, "method": method, "body": body})
    if not allow_error:
        assert result["status"] < 400, (path, result["status"], result["data"])
    return result


def session_id(page):
    page.wait_for_function("!!document.querySelector('[data-session-id][aria-current=page]')")
    return page.locator('[data-session-id][aria-current="page"]').get_attribute("data-session-id")


def new_conversation(page):
    with page.expect_response(lambda response: response.request.method == "POST" and urlparse(response.url).path == "/api/sessions") as response:
        page.locator(".new-btn").click()
    assert response.value.status == 200, response.value.text()
    sid = response.value.json()["session"]["id"]
    page.locator(f'[data-session-id="{sid}"][aria-current="page"]').wait_for()
    return sid


def select_tab(page, name):
    page.get_by_role("tab", name=name, exact=True).click()


def select_session(page, sid):
    from playwright.sync_api import expect
    row = page.locator(f'[data-session-id="{sid}"]')
    row.click()
    expect(row).to_have_attribute('aria-current', 'page')


def open_record_guide(page):
    navigation = page.get_by_role('navigation', name='工作台导航')
    if navigation.is_visible():
        navigation.get_by_role('button', name='工作台', exact=True).click()
    select_tab(page, '农事')
    page.get_by_role('button', name='去聊天记农事', exact=True).click()


def open_upload_queue(page):
    queue = page.get_by_label('上传队列管理', exact=True)
    if queue.get_attribute('open') is None:
        queue.locator(':scope > summary').click()
    return queue


def open_basemap_controls(page):
    workspace = page.get_by_label('独立地图工作区', exact=True)
    controls = workspace.get_by_label('在线底图配置', exact=True)
    if not controls.is_visible():
        workspace.get_by_role('button', name='底图切换', exact=True).click()
    if controls.locator('details').get_attribute('open') is None:
        controls.locator('summary').click()
    return controls


def open_map_inputs(page):
    controls = page.get_by_label('地图输入与引用', exact=True)
    if controls.get_attribute('open') is None:
        controls.locator(':scope > summary').click()
    return controls


def open_media_review(page):
    summary = page.locator('summary').filter(has_text='附件校对与引用')
    summary.wait_for()
    if summary.locator('..').get_attribute('open') is None:
        summary.click()
    return page.get_by_label('媒体附件校对', exact=True)


def choose_upload(page, files):
    with page.expect_file_chooser() as chooser:
        page.get_by_role('button', name='上传文件', exact=True).click()
    chooser.value.set_files(files)


def wait_run(page, sid, *, excluding=(), statuses=("completed",), timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        runs = request(page, f"/api/runs?session_id={sid}")["data"]["runs"]
        candidates = [run for run in runs if run["id"] not in excluding]
        if candidates:
            run = candidates[0]
            if run["status"] in statuses:
                return run
            if run["status"] in {"failed", "cancelled", "interrupted"} and run["status"] not in statuses:
                raise AssertionError(("unexpected terminal run", run))
        time.sleep(.1)
    raise AssertionError(("run state timeout", sid, statuses))


def open_result(page, filename):
    page.get_by_role("button", name="打开结果：" + filename, exact=True).last.click()
    page.locator('[aria-label="工件预览"]').get_by_text(filename, exact=False).first.wait_for()


def platform_checks(page, output, checks):
    sid = new_conversation(page)
    select_tab(page, "技能")
    page.locator('[data-skill-name="research-results"]').wait_for()
    assert page.locator('[data-skill-name="agri-structed"]').count() == 0
    assert not page.locator('[data-agri-open="record"]').is_visible()
    page.locator('[data-skill-name="research-results"]').get_by_role("button", name="本次使用", exact=True).click()
    page.locator("#prompt-input").fill("生成研究结果样例，用于验收；不是实测或真实预测。")
    page.locator("#send-btn").click()
    run = wait_run(page, sid)
    assert run['skill_name'] == 'research-results' and run['status'] == 'completed'
    assert not page.locator('#active-skill').is_visible()
    artifacts = request(page, f"/api/artifacts?run_id={run['id']}")["data"]["artifacts"]
    assert {item["filename"] for item in artifacts} == {"summary.csv", "comparison.chart.json", "area.geojson", "report.html", "figure.png"}
    checks.extend(["native_selected_non_agri_skill", "real_bash_and_five_immutable_artifacts"])
    page.get_by_role("button", name="打开结果：comparison.chart.json", exact=True).wait_for()
    open_result(page, "comparison.chart.json")
    chart = page.locator('[data-library="echarts"]')
    chart.wait_for()
    assert chart.get_attribute("data-library-version") == "5.6.0"
    chart.locator("canvas").first.wait_for()
    chart.get_by_role("button", name="数值表", exact=True).click()
    assert chart.get_by_role("columnheader", name="方案 A", exact=True).count() == 1
    assert chart.get_by_role("cell", name="520", exact=True).count() == 1
    for value in ("540", "560", "580", "600", "620"):
        assert chart.get_by_role("cell", name=value, exact=True).count() >= 1
    events = request(page, f"/api/runs/{run['id']}")["data"]["events"]
    assert len([event for event in events if event['type'] == 'tool_start']) == 6
    chart.get_by_role("checkbox", name="方案 A", exact=True).click()
    assert chart.get_by_role("columnheader", name="方案 A", exact=True).count() == 0
    chart.get_by_role("checkbox", name="方案 A", exact=True).click()
    chart.get_by_label("图表主题", exact=True).click()
    page.get_by_role("option", name="深色", exact=True).click()
    assert chart.get_attribute("data-mode") == "dark"
    chart.get_by_role("button", name="图表", exact=True).click()
    canvas = chart.locator("canvas").first
    before = canvas.bounding_box()["width"]
    handle = page.get_by_role("separator", name="调整工作台宽度", exact=True)
    box = handle.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down(); page.mouse.move(box["x"] - 100, box["y"] + box["height"] / 2, steps=8); page.mouse.up()
    page.wait_for_function("({before}) => Math.abs(document.querySelector('[data-library=echarts] canvas').getBoundingClientRect().width - before) > 20", arg={"before": before})
    with page.expect_download() as download:
        chart.get_by_role("button", name="导出 PNG", exact=True).click()
    png = output / "chart-export.png"
    download.value.save_as(png)
    assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n") and png.stat().st_size > 1000
    page.screenshot(path=str(output / "01-react-chart.png"), full_page=True)
    checks.extend(["real_echarts_5_6_0", "chart_values_and_legend", "dark_palette", "resizable_panel_observer", "real_png_export"])
    old_chart = chart.get_by_role("img").element_handle()
    assert old_chart.get_attribute("_echarts_instance_")
    chart.get_by_role("checkbox", name="方案 A", exact=True).click()

    open_result(page, "area.geojson")
    assert old_chart.evaluate("node => !node.isConnected && !node.getAttribute('_echarts_instance_')")
    checks.append("real_echarts_disposed_on_preview_unmount")
    map_root = page.locator('[data-library="leaflet"]')
    map_root.wait_for()
    assert map_root.get_attribute("data-library-version") == "1.9.4"
    map_root.get_by_text("要素表（2）", exact=True).click()
    map_root.get_by_role("button", name="2", exact=True).click()
    assert map_root.locator('.leaflet-tile-pane img').count() == 0
    assert "<img src=x" in map_root.get_by_label("要素属性").inner_text()
    assert map_root.locator("img[onerror]").count() == 0
    map_root.get_by_label("地图模式", exact=True).click()
    page.get_by_role("option", name="多边形选区", exact=True).click()
    assert map_root.locator(".leaflet-popup").count() == 0
    plot = map_root.get_by_label("GeoJSON结果地图", exact=True)
    for x, y in ((.25, .3), (.68, .3), (.6, .72)):
        size = plot.bounding_box()
        plot.click(position={"x": size["width"] * x, "y": size["height"] * y})
    map_root.get_by_role("button", name="完成绘制", exact=True).click()
    with page.expect_download() as download:
        map_root.get_by_role("button", name="导出选区", exact=True).click()
    selection = output / "selection.geojson"
    download.value.save_as(selection)
    polygon = json.loads(selection.read_text())["features"][0]["geometry"]
    assert polygon["type"] == "Polygon"
    ring = polygon["coordinates"][0]
    assert len(ring) == 4 and ring[0] == ring[-1]
    assert all(-180 <= value[0] <= 180 and -90 <= value[1] <= 90 for value in ring)
    assert not page.evaluate("window.__mapXss === 1")
    page.screenshot(path=str(output / "02-react-map.png"), full_page=True)
    checks.extend(["real_leaflet_1_9_4", "safe_feature_properties", "popup_removed_before_drawing", "fixed_three_click_closed_polygon_export"])

    old_map = plot.element_handle()
    assert old_map.evaluate("node => !!node._leaflet_id")
    open_result(page, "report.html")
    assert old_map.evaluate("node => !node.isConnected && !node._leaflet_id")
    open_result(page, "comparison.chart.json")
    assert chart.get_attribute("data-mode") == "dark"
    assert not chart.get_by_role("checkbox", name="方案 A", exact=True).is_checked()
    assert chart.get_by_role("img").get_attribute("_echarts_instance_")
    chart.locator("canvas").first.wait_for()
    chart.get_by_role("checkbox", name="方案 A", exact=True).click()
    open_result(page, "area.geojson")
    assert map_root.get_by_label("GeoJSON结果地图", exact=True).evaluate("node => !!node._leaflet_id")
    map_root.get_by_text("要素表（2）", exact=True).wait_for()
    checks.extend(["real_leaflet_removed_on_preview_unmount", "chart_remount_restores_artifact_preferences", "map_remount_restores_result_features"])
    open_result(page, "report.html")
    frame = page.locator('iframe[title="report.html"]')
    frame.wait_for()
    assert frame.get_attribute("sandbox") == ""
    page.frame_locator('iframe[title="report.html"]').get_by_role("heading", name="离线样例报告").wait_for()
    assert page.frame_locator('iframe[title="report.html"]').locator('script,img,iframe').count() == 0
    assert not page.evaluate("window.__reportXss === 1")
    open_result(page, "figure.png")
    image = page.locator('[aria-label="工件预览"] img')
    image.wait_for()
    page.wait_for_function("document.querySelector('[aria-label=工件预览] img')?.naturalWidth === 32")
    checks.extend(["sandboxed_html_report", "real_png_preview"])
    page.set_viewport_size({"width": 390, "height": 844})
    page.get_by_role("navigation", name="工作台导航").get_by_role("button", name="工作台", exact=True).click()
    page.get_by_role("tab", name="工件", exact=True).wait_for()
    page.get_by_role('button', name='结果列表', exact=True).click()
    chart_id = next(item['id'] for item in artifacts if item['filename'] == 'comparison.chart.json')
    page.locator(f'[data-artifact-id="{chart_id}"]').click()
    page.locator('[data-library="echarts"] canvas').first.wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.screenshot(path=str(output / "03-react-mobile.png"), full_page=True)
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='对话', exact=True).click()
    send = page.locator('#send-btn').bounding_box()
    assert send and send['x'] >= 0 and send['x'] + send['width'] <= 391
    checks.append("mobile_single_column_without_drawers")
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.reload(wait_until="domcontentloaded")
    select_session(page, sid)
    select_tab(page, "工件")
    for artifact in artifacts:
        page.locator(f'[data-artifact-id="{artifact["id"]}"]').wait_for()
    restored = request(page, f"/api/artifacts?run_id={run['id']}")["data"]["artifacts"]
    assert {item["id"] for item in restored} == {item["id"] for item in artifacts}
    csv = next(item for item in artifacts if item["filename"] == "summary.csv")
    page.locator(f'[data-artifact-id="{csv["id"]}"]').click()
    preview = page.locator('[aria-label="工件预览"]')
    preview.get_by_role("table").wait_for()
    with page.expect_download() as download:
        preview.get_by_role("link", name="下载原文件", exact=True).click()
    path = output / "summary.csv"
    download.value.save_as(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == csv["sha256"]
    checks.append("artifact_history_refresh_real_csv_preview_and_download")
    return sid, run


def owner_isolation(page, browser, base, restrict, scenario, checks, errors, failures):
    visitor_context = browser.new_context()
    visitor_context.route("**/*", restrict)
    visitor = visitor_context.new_page()
    visitor.on("pageerror", lambda error: errors.append(str(error)))
    visitor.on("response", lambda response: failures.append((response.status, urlparse(response.url).path)) if response.status >= 500 else None)
    try:
        visitor.goto(base + "/chat", wait_until="domcontentloaded")
        visitor.get_by_role("button", name="首次使用？创建账户", exact=True).click()
        visitor.locator("#login-username").fill("modern_visitor")
        visitor.locator("#login-pwd").fill("Local-visitor-acceptance-2026!")
        visitor.locator("#auth-submit-btn").click()
        visitor.locator("#login-overlay").wait_for(state="hidden")
        owner_sid = session_id(page)
        assert request(visitor, f"/api/sessions/{owner_sid}", allow_error=True)["status"] == 404
        assert request(visitor, f"/api/config?sid={owner_sid}", allow_error=True)["status"] == 404
        visitor_sid = request(visitor, "/api/sessions", method="POST", body={"title": "Visitor isolation"})["data"]["session"]["id"]
        assert not request(visitor, f"/api/config?sid={visitor_sid}")["data"]["api_keys_configured"]["dashscope"]
        checks.append("cross_user_session_configuration_and_asr_key_isolation")
        runs = request(page, "/api/runs?limit=1")["data"]["runs"]
        if runs:
            rid = runs[0]["id"]
            for suffix in ("files", "logs"):
                assert request(visitor, f"/api/runs/{rid}/{suffix}", allow_error=True)["status"] == 404
            assert request(visitor, f"/api/runs/{rid}/file?path=analysis.py", allow_error=True)["status"] == 404
            checks.append("cross_user_files_and_logs_404")
        artifacts = request(page, "/api/artifacts?limit=1")["data"]["artifacts"]
        if artifacts:
            assert request(visitor, f"/api/artifacts/{artifacts[0]['id']}/download", allow_error=True)["status"] == 404
            checks.append("cross_user_artifact_download_404")
        if scenario in {"uploads", "files", "preview"}:
            assets = request(page, "/api/data-assets")["data"]["assets"]
            assert assets
            assert request(visitor, "/api/data-assets")["data"]["assets"] == []
            assert request(visitor, f'/api/data-assets/{assets[0]["id"]}', allow_error=True)["status"] == 404
            assert request(visitor, f'/api/data-assets/{assets[0]["id"]}/download', allow_error=True)["status"] == 404
            checks.append("cross_user_upload_assets_and_download_404")
        if scenario == "maps":
            references = page.get_by_label('本轮地图引用', exact=True).locator('[data-map-reference]').all()
            assert references, 'expected current map references for owner isolation'
            for reference_node in references:
                packet_id = reference_node.get_attribute('data-map-reference')
                asset = request(page, f'/api/data-assets/{packet_id}')["data"]
                reference = {"packet_id": packet_id, "sha256": asset["sha256"]}
                assert request(visitor, f'/api/map-packets/{owner_sid}/{packet_id}?sha256={asset["sha256"]}', allow_error=True)["status"] == 404
                assert request(visitor, '/api/prompt', method='POST', body={"session_id": visitor_sid, "prompt": "read map", "map_context": reference, "request_key": "visitor-map-context-" + packet_id}, allow_error=True)["status"] == 404
                assert request(visitor, f'/api/data-assets/{packet_id}/download', allow_error=True)["status"] == 404
            checks.append("cross_user_map_packet_prompt_and_input_assets_404")
        if scenario == "gis":
            providers = request(page, f'/api/map-providers/{owner_sid}')["data"]["providers"]
            active = next(item for item in providers if item['enabled'])
            endpoint = f'/api/map-tiles/{owner_sid}/{active["provider"]}/{active["revision"]}/{active["layers"][0]}/1/0/0'
            assert request(visitor, f'/api/map-providers/{owner_sid}', allow_error=True)['status'] == 404
            assert request(visitor, f'/api/map-providers/{owner_sid}/{active["provider"]}', method='PUT', body={"enabled": False}, allow_error=True)['status'] == 404
            assert request(visitor, endpoint, allow_error=True)['status'] == 404
            assert request(visitor, f'/api/map-search/{owner_sid}', allow_error=True)['status'] == 404
            assert request(visitor, f'/api/map-search/{owner_sid}', method='POST', body={
                'query': '合成地点', 'service_host': 'nominatim.openstreetmap.org',
                'contact': 'https://example.invalid/offline-gis-contact', 'network_consent': True, 'license_confirmed': True,
            }, allow_error=True)['status'] == 404
            checks.append('cross_user_search_metadata_and_private_cache_are_isolated')
            own = request(visitor, f'/api/map-providers/{visitor_sid}')["data"]["providers"]
            assert all(not item['key_configured'] and not item['enabled'] for item in own)
            checks.append('cross_user_gis_credentials_grants_and_cached_tiles_are_isolated')
        if scenario == "preview":
            packages = request(page, "/api/artifacts?limit=100")["data"]["artifacts"]
            package = next(item for item in packages if item["kind"] == "viz" and item["metadata"].get("resource_count"))
            manifest = request(page, f'/api/artifacts/{package["id"]}/manifest')["data"]
            resource = manifest["resources"][0]
            assert request(visitor, f'/api/artifacts/{package["id"]}/manifest', allow_error=True)["status"] == 404
            endpoint = f'/api/artifacts/{package["id"]}/resources/{resource["asset_id"]}'
            for action in ("preview", "download"):
                assert request(visitor, endpoint + f'/{action}?sha256={resource["sha256"]}', allow_error=True)["status"] == 404
            assert request(visitor, f'/api/data-assets/{assets[0]["id"]}/preview?sha256={assets[0]["sha256"]}', allow_error=True)["status"] == 404
            checks.append("cross_user_viz_resources_manifest_and_data_preview_404")
        if scenario == "files":
            assert request(visitor, f"/api/session-files/{owner_sid}", allow_error=True)["status"] == 404
            assert request(visitor, f"/api/session-files/{visitor_sid}?space=uploads")["data"]["entries"] == []
            checks.append("cross_user_session_file_browser_404")
        if scenario == "agri":
            records = request(page, "/api/agri/records")["data"]["records"]
            assert records and request(visitor, "/api/agri/records")["data"]["records"] == []
            assert request(visitor, f"/api/agri/records/{records[0]['id']}", allow_error=True)["status"] == 404
            checks.append("cross_user_farming_records_404")
    finally:
        visitor_context.close()


def wait_server(process, base):
    deadline = time.monotonic() + 30
    while True:
        if process.poll() is not None: raise RuntimeError("fixture server exited; see server.log")
        try:
            with urlopen(base + "/chat", timeout=.5) as response:
                if response.status == 200: return
        except OSError:
            if time.monotonic() >= deadline: raise RuntimeError("server readiness timed out")
            time.sleep(.1)


def source_hashes(dist_dir=None):
    files = list((ROOT / 'jjkingcode/web').glob('*.py'))
    files += list((ROOT / 'jjkingcode/web/routers').glob('*.py'))
    files += list((ROOT / 'jjkingcode/voice').glob('*.py'))
    files += [ROOT / 'pyproject.toml', ROOT / 'jjkingcode/tools/documents.py', ROOT / 'jjkingcode/tools/artifacts.py']
    files += [ROOT / 'jjkingcode' / name for name in ('agent.py', 'runtime.py', 'tool_registry.py',
              'tools/__init__.py', 'tools/interaction.py', 'skill/executor.py', 'skill/tools.py')]
    files += [path for path in (ROOT / 'jjkingcode/web/frontend/src').rglob('*')
              if path.is_file() and path.suffix in {'.ts', '.tsx', '.js', '.css', '.json'}]
    files += list((ROOT / 'tests').glob('*acceptance.py'))
    files += list((ROOT / 'tests').glob('modern_*_checks.py'))
    files += [path for path in (ROOT / 'jjkingcode/web/dist').rglob('*') if path.is_file()]
    hashes = {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in sorted(files)}
    if dist_dir is not None:
        dist_dir = Path(dist_dir).resolve()
        for path in sorted(item for item in dist_dir.rglob('*') if item.is_file()):
            try:
                label = str(path.relative_to(ROOT))
            except ValueError:
                label = str(Path('build') / path.relative_to(dist_dir))
            hashes[label] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def run(scenario, output=None, dist_dir=None):
    if dist_dir is not None:
        dist_dir = Path(dist_dir).resolve()
        if not dist_dir.is_dir():
            raise ValueError("--dist must name an existing directory")
    from playwright.sync_api import sync_playwright
    before_hashes = source_hashes(dist_dir)
    output = Path(tempfile.mkdtemp(prefix="modern-workbench-")) if output is None else output.resolve()
    if not output.exists(): output.mkdir(mode=0o700, parents=True)
    elif any(output.iterdir()): raise ValueError("output must be new or empty")
    home = output / "home"; home.mkdir(mode=0o700)
    project = home / "project"; project.mkdir(mode=0o700)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0)); port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    log = (output / "server.log").open("w", encoding="utf-8")
    environment = isolated_environment(home)
    command = [sys.executable, str(Path(__file__).resolve()), "--serve", str(port), "--scenario", scenario, "--home", str(home)]
    if dist_dir is not None:
        command.extend(["--dist", str(dist_dir)])
    def launch():
        # PYTHONPATH retains repository imports without discovering its project Skills.
        return subprocess.Popen(command, cwd=project, env=environment, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    process = launch()
    def restart(*, crash=False):
        nonlocal process
        process.kill() if crash else process.terminate()
        process.wait(timeout=20)
        process = launch()
        wait_server(process, base)
    checks, external, errors, failures, requests, frames = [], [], [], [], [], []
    result = {"status": "FAIL", "scenario": scenario, "providers": "offline stream; real FastAPI/Uvicorn/React/native tools/SQLite"}
    try:
        wait_server(process, base)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"], env=browser_font_environment(output))
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True, permissions=["microphone"])
                def local(url): return urlparse(url).scheme in {"blob", "data", "about"} or urlparse(url).hostname in {"127.0.0.1", "localhost", "::1"}
                def restrict(route):
                    if local(route.request.url): requests.append((route.request.method, urlparse(route.request.url).path)); route.continue_()
                    else: external.append(route.request.url); route.abort()
                context.route("**/*", restrict)
                if hasattr(context, "route_web_socket"):
                    def websocket(ws):
                        if local(ws.url): ws.connect_to_server()
                        else: external.append(ws.url); ws.close()
                    context.route_web_socket("**/*", websocket)
                page = context.new_page(); page.set_default_timeout(20000)
                page.add_init_script("window.__micCalls=0;const capture=navigator.mediaDevices?.getUserMedia?.bind(navigator.mediaDevices);if(capture)navigator.mediaDevices.getUserMedia=(value)=>{window.__micCalls++;return capture(value);};")
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("websocket", lambda ws: ws.on("framesent", lambda payload: capture_control_frame(payload, frames)))
                page.on("response", lambda response: failures.append((response.status, urlparse(response.url).path)) if response.status >= 500 else None)
                try:
                    page.goto(base + "/chat", wait_until="domcontentloaded")
                    page.locator("#login-username").fill("modern_acceptance")
                    page.locator("#login-pwd").fill("Local-modern-acceptance-2026!")
                    page.locator("#auth-submit-btn").click()
                    page.locator("#login-overlay").wait_for(state="hidden")
                    checks.append("react_login_real_cookie_auth")
                    if scenario in {"platform", "workspace"}:
                        sid, source = platform_checks(page, output, checks)
                        if scenario == "workspace":
                            from modern_workspace_checks import workspace_checks
                            workspace_checks(page, output, checks, sid, source, restart)
                    elif scenario == "terminal":
                        from modern_terminal_checks import terminal_checks
                        terminal_checks(page, output, home, checks)
                    elif scenario == "gis":
                        from modern_gis_checks import gis_checks
                        gis_checks(page, output, home, checks)
                    elif scenario == "maps":
                        from modern_map_checks import map_checks
                        map_checks(page, output, checks)
                    elif scenario == "preview":
                        from modern_preview_checks import preview_checks
                        preview_checks(page, output, checks)
                    elif scenario == "raster":
                        from modern_preview_checks import raster_checks
                        raster_checks(page, output, checks)
                    elif scenario == "files":
                        from modern_session_files_checks import file_checks
                        file_checks(page, output, checks)
                    elif scenario == "uploads":
                        from modern_uploads_checks import uploads_checks
                        uploads_checks(page, output, checks)
                    elif scenario == "speech":
                        from modern_speech_checks import speech_checks
                        speech_checks(page, output, home, checks, frames)
                    elif scenario == "contract":
                        from modern_contract_checks import contract_checks
                        contract_checks(page, output, checks, restart, frames)
                    else:
                        from modern_agri_checks import agri_checks
                        agri_checks(page, output, home, checks, frames)
                    owner_isolation(page, browser, base, restrict, scenario, checks, errors, failures)
                    assert not any(path.startswith(('/api/agri/drafts', '/api/agri/attachments')) for _, path in requests)
                    assert not external and not errors and not failures, (external, errors, failures)
                    result["status"] = "PASS"
                except Exception:
                    page.screenshot(path=str(output / "failure.png"), full_page=True)
                    raise
            finally: browser.close()
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        after_hashes = source_hashes(dist_dir)
        if before_hashes != after_hashes:
            result.update(status="FAIL", error="Source or production build changed during acceptance")
        result.update(source_hashes=before_hashes, sources_unchanged=before_hashes == after_hashes,
                      checks=checks, requests=len(requests), external_requests=external, page_errors=errors, server_errors=failures)
        (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        process.terminate()
        try: process.wait(timeout=20)
        except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
        log.close()
        print(f"{result['status']}: {output / 'result.json'}", flush=True)
    assert result['status'] == 'PASS', result.get('error')
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["platform", "workspace", "agri", "contract", "terminal", "speech", "uploads", "files", "preview", "raster", "maps", "gis"], default="platform",
                        help="terminal verifies retired-route boundaries; it does not start an interactive terminal")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--serve", type=int)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--dist", type=Path, help="serve this candidate frontend build for the selected scenario")
    args = parser.parse_args()
    if args.serve is not None: serve(args.scenario, args.serve, args.home, args.dist)
    else: run(args.scenario, args.output, args.dist)


if __name__ == "__main__": main()
