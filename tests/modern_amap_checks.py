"""Local SDK-shaped fixture, not downloaded JavaScript or a real AMap engine."""
import json
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect
from browser_modern_acceptance import open_basemap_controls, request

PUBLIC_KEY = 'SYNTHETIC_PUBLIC_AMAP_KEY_12345'
SECURITY_KEY = 'SYNTHETIC_PRIVATE_AMAP_CODE_67890'

# Deliberately marked synthetic. Only camera/overlay/events are simulated; the real
# browser, React, WGS84 adapter, proxy authorization, JSONP and map packet are exercised.
SDK_FIXTURE = r'''(() => {
  const trace = window.__amapFixture = { maps: [], destroyed: 0, callbacks: 0, sdk: 'OFFLINE_FIXTURE_NOT_AMAP' };
  const key = new URL(document.currentScript.src).searchParams.get('key');
  class Events {
    constructor() { this.events = new Map(); }
    on(name, callback) { const values=this.events.get(name)||new Set(); values.add(callback); this.events.set(name,values); }
    off(name, callback) { if(callback)this.events.get(name)?.delete(callback);else this.events.delete(name); }
    emit(name, event={}) { for(const callback of this.events.get(name)||[])callback(event); }
  }
  const point = (values) => ({getLng:()=>values[0],getLat:()=>values[1]});
  class Bounds {
    constructor(southWest,northEast){this.southWest=southWest;this.northEast=northEast;}
    getSouthWest(){return point(this.southWest);} getNorthEast(){return point(this.northEast);}
  }
  class Overlay extends Events {
    constructor(options){super();this.options={...options};}
    setOptions(options){Object.assign(this.options,options);}
  }
  class MockMap extends Events {
    constructor(host,options){
      super();this.host=host;this.options=options;this.center=[...options.center];this.zoom=options.zoom;this.layers=new Set();this.dead=false;
      this.canvas=document.createElement('canvas');this.canvas.dataset.amapFixture='synthetic';this.canvas.setAttribute('aria-label','离线SDK模拟画布（非高德地图）');host.appendChild(this.canvas);
      this.canvas.addEventListener('click',event=>this.emit('click',{lnglat:this.location(event),originEvent:event}));
      this.canvas.addEventListener('mousemove',event=>this.emit('mousemove',{lnglat:this.location(event),originEvent:event}));
      trace.maps.push(this);this.resize();
      const script=document.createElement('script');script.src=window._AMapSecurityConfig.serviceHost+'/v3/log/init?key='+encodeURIComponent(key)+'&callback=AMap.__fixtureCallback&product=JsInit';document.head.appendChild(script);
    }
    assertAlive(){if(this.dead)throw Error('fixture map used after destruction');}
    location(event){const box=this.canvas.getBoundingClientRect();return point([this.center[0]+(event.clientX-box.left-box.width/2)/10000,this.center[1]-(event.clientY-box.top-box.height/2)/10000]);}
    getCenter(){return point(this.center);} getZoom(){return this.zoom;}
    getBounds(){return new Bounds([this.center[0]-.02,this.center[1]-.02],[this.center[0]+.02,this.center[1]+.02]);}
    setZoomAndCenter(zoom,center){this.assertAlive();this.zoom=zoom;this.center=[...center];this.draw();this.emit('moveend');this.emit('zoomend');}
    setBounds(bounds){this.center=[(bounds.southWest[0]+bounds.northEast[0])/2,(bounds.southWest[1]+bounds.northEast[1])/2];this.draw();this.emit('moveend');}
    setFitView(layers=[]){const first=layers.find(layer=>layer.options.center);if(first)this.center=[...first.options.center];this.draw();this.emit('moveend');}
    setStatus(){} addControl(){}
    add(layers){this.assertAlive();for(const layer of Array.isArray(layers)?layers:[layers])this.layers.add(layer);this.draw();}
    remove(layers){this.assertAlive();for(const layer of Array.isArray(layers)?layers:[layers])this.layers.delete(layer);this.draw();}
    resize(){this.assertAlive();this.canvas.width=this.host.clientWidth||500;this.canvas.height=this.host.clientHeight||400;this.canvas.style.width='100%';this.canvas.style.height='100%';this.draw();}
    draw(){
      if(this.dead)return;const ctx=this.canvas.getContext('2d'),w=this.canvas.width,h=this.canvas.height;
      ctx.fillStyle='#eee';ctx.fillRect(0,0,w,h);ctx.strokeStyle='#bbb';ctx.lineWidth=1;
      for(let x=0;x<w;x+=32){ctx.beginPath();ctx.moveTo(x,0);ctx.lineTo(x,h);ctx.stroke();}
      for(let y=0;y<h;y+=32){ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(w,y);ctx.stroke();}
      ctx.fillStyle='#333';ctx.font='14px sans-serif';ctx.fillText('OFFLINE SDK FIXTURE / NOT AMAP',12,24);
      const pixel=value=>[w/2+(value[0]-this.center[0])*10000,h/2-(value[1]-this.center[1])*10000];
      for(const layer of this.layers){const options=layer.options;ctx.strokeStyle=options.strokeColor||'#2a78d6';ctx.fillStyle=options.fillColor||'#2a78d6';ctx.lineWidth=options.strokeWeight||2;
        if(options.center){const [x,y]=pixel(options.center);ctx.beginPath();ctx.arc(x,y,options.radius||6,0,Math.PI*2);ctx.fill();ctx.stroke();}
        else if(options.path){const path=Array.isArray(options.path[0]?.[0])?options.path[0]:options.path;ctx.beginPath();path.forEach((value,index)=>{const [x,y]=pixel(value);index?ctx.lineTo(x,y):ctx.moveTo(x,y);});ctx.stroke();}
      }
    }
    destroy(){this.dead=true;this.events.clear();this.layers.clear();this.canvas.remove();trace.destroyed++;}
  }
  window.AMap={Map:MockMap,CircleMarker:Overlay,Polyline:Overlay,Polygon:Overlay,Bounds,Scale:class{},TileLayer:{Satellite:class{},RoadNet:class{}},__fixtureCallback:()=>{trace.callbacks++;}};
})();'''


def amap_checks(page, workspace, output, home, checks):
    mocked = []
    def official_script(route):
        query = parse_qs(urlsplit(route.request.url).query)
        assert query['key'] == [PUBLIC_KEY] and query['v'] == ['2.0']
        mocked.append(route.request.url)
        route.fulfill(status=200, content_type='application/javascript', body=SDK_FIXTURE)
    page.route('https://webapi.amap.com/maps?*', official_script)
    controls = workspace.get_by_label('在线底图配置', exact=True)
    source = controls.get_by_label('底图来源', exact=True)
    assert mocked == []
    workspace.get_by_label('地图定位经度', exact=True).fill('116.404')
    workspace.get_by_label('地图定位纬度', exact=True).fill('39.915')
    workspace.get_by_role('button', name='定位坐标', exact=True).click()
    source.select_option('amap-vector')
    expect(controls.get_by_role('button', name='启用此底图／手动重试', exact=True)).to_be_disabled()
    controls.get_by_label('地图专用Key', exact=True).fill(PUBLIC_KEY)
    controls.get_by_label('高德安全密钥', exact=True).fill(SECURITY_KEY)
    controls.get_by_role('checkbox', name='我同意将当前视口', exact=False).check()
    controls.get_by_role('checkbox', name='我已核对当前使用资格', exact=False).check()
    expect(controls.get_by_role('button', name='启用此底图／手动重试', exact=True)).to_be_disabled()
    controls.get_by_role('checkbox', name='允许此独立Web Key在官方SDK', exact=False).check()
    with page.expect_response(lambda response: '/_AMapService/v3/log/init' in response.url) as proxy:
        controls.get_by_role('button', name='启用此底图／手动重试', exact=True).click()
    assert proxy.value.status == 200 and SECURITY_KEY not in proxy.value.text()
    page.wait_for_function('window.__amapFixture?.callbacks === 1')
    renderer = workspace.locator('[data-library="amap"]')
    expect(renderer).to_have_attribute('data-sdk-state', 'created')
    assert len(mocked) == 1
    assert SECURITY_KEY not in page.content()
    assert page.evaluate('Object.keys(window._AMapSecurityConfig)') == ['serviceHost']
    upstream = json.loads((home / 'amap-proxy.json').read_text())
    assert upstream[0]['security_key'] == SECURITY_KEY
    checks.append('amap_three_consents_public_key_only_official_loader_and_secret_proxy_jsonp')
    center = page.evaluate('window.__amapFixture.maps[0].center')
    assert abs(center[0] - 116.41024449916938) < 1e-8 and abs(center[1] - 39.91640428150164) < 1e-8
    workspace.get_by_role('button', name='底图切换', exact=True).click()
    workspace.get_by_role('button', name='标记点绘制', exact=True).click()
    canvas = renderer.get_by_label('离线SDK模拟画布（非高德地图）', exact=True)
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    canvas.click(position={'x': box['width'] / 2, 'y': box['height'] / 2})
    workspace.get_by_role('toolbar', name='地图浮动工具栏').get_by_role('button', name='完成绘制', exact=True).click()
    expect(workspace.get_by_label('地图引用范围', exact=True)).to_have_value('features')
    with page.expect_download() as download:
        workspace.get_by_role('button', name='导出选区', exact=True).click()
    target = output / 'amap-selection.geojson'
    download.value.save_as(str(target))
    point = json.loads(target.read_text())['features'][0]['geometry']['coordinates']
    # Pixel-center subpixel rounding can contribute up to one source-display pixel.
    assert abs(point[0] - 116.404) < .0002 and abs(point[1] - 39.915) < .0002
    assert point != center
    workspace.get_by_label('地图引用范围', exact=True).select_option('features')
    with page.expect_response(lambda response: '/api/map-packets/' in response.url and response.request.method == 'POST') as packet_response:
        workspace.get_by_role('button', name='从地图发送到对话', exact=True).click()
    assert packet_response.value.status == 200
    packet = packet_response.value.json()
    detail = request(page, f'/api/map-packets/{packet["session_id"]}/{packet["reference"]["packet_id"]}?sha256={packet["reference"]["sha256"]}')['data']
    assert detail['snapshot']['crs'] == 'EPSG:4326' and detail['snapshot']['origin']['display_crs'] == 'GCJ02'
    assert detail['snapshot']['origin']['approximate'] and detail['snapshot']['features']['features'][0]['geometry']['coordinates'] == point
    canvas.scroll_into_view_if_needed()
    page.screenshot(path=str(output / '06-offline-amap-adapter.png'), full_page=True)
    checks.append('amap_reference_vector_display_inverse_drawing_export_and_immutable_wgs84_packet')
    open_basemap_controls(page)
    source.select_option('amap-vector')
    active = next(item for item in request(page, f'/api/map-providers/{packet["session_id"]}')['data']['providers'] if item['provider'] == 'amap-vector')
    controls.get_by_role('button', name='关闭此来源并清除凭据', exact=True).click()
    page.wait_for_function('window.__amapFixture.destroyed === 1')
    expect(renderer).not_to_be_visible()
    workspace.get_by_text('所选范围源自GCJ02近似显示/反变换', exact=False).wait_for()
    with page.expect_response(lambda response: '/api/map-packets/' in response.url and response.request.method == 'POST') as offline_quote:
        workspace.get_by_role('button', name='从地图发送到对话', exact=True).click()
    assert offline_quote.value.status == 200
    second = offline_quote.value.json()
    second_detail = request(page, f'/api/map-packets/{second["session_id"]}/{second["reference"]["packet_id"]}?sha256={second["reference"]["sha256"]}')['data']
    assert second_detail['snapshot']['basemap'] == 'none' and second_detail['snapshot']['origin']['approximate']
    assert second_detail['snapshot']['origin']['display_crs'] == 'GCJ02'
    assert second_detail['snapshot']['features']['features'][0]['geometry']['coordinates'] == point
    checks.append('amap_drawing_uncertainty_survives_switch_to_local_and_new_immutable_quote')
    status = request(page, f'/api/map-providers/{packet["session_id"]}')['data']['providers']
    value = next(item for item in status if item['provider'] == 'amap-vector')
    assert not value['enabled'] and not value['security_key_configured']
    launch = request(page, f'/api/map-amap/{packet["session_id"]}/amap-vector/{active["revision"]}/launch', allow_error=True)
    assert launch['status'] == 403
    assert len(mocked) == 1
    checks.append('amap_close_destroys_sdk_instance_clears_credentials_and_never_falls_back_to_bare_tiles')
    (output / 'amap-sdk-fixture-requests.json').write_text(json.dumps(mocked), encoding='utf-8')
