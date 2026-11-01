import { useEffect, useMemo, useRef, useState } from 'react';
import type { Feature, FeatureCollection, Geometry, Position } from 'geojson';
import type { MapPreviewState } from '@/types/preview';
import { apiRequest } from '@/lib/api';
import { usableBasemap } from '@/lib/gis';
import { loadAmap, parseAmapLaunch, type AmapEvent, type AmapInstance, type AmapOverlay, type AmapPoint, type AmapSdk } from '@/lib/amapSdk';
import { displayGeometry, gcjToWgs, wgsToGcj } from '@/lib/mapCoordinates';
import { appendDrawingPoint, drawingProperties, finishDrawing, isPathSelfIntersecting, isPolygonSelfIntersecting, minimumPoints, popDrawingPoint, type MapMode } from '@/lib/mapDrawing';
import { ErrorNotice, display, downloadBlob } from '@/components/Feedback';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { MapViewerProps } from './MapViewer';

function shapes(sdk: AmapSdk, geometry: Geometry, options: Record<string, unknown>): AmapOverlay[] {
  if (geometry.type === 'GeometryCollection') return geometry.geometries.flatMap((item) => shapes(sdk, item, options));
  if (geometry.type === 'Point') return [new sdk.CircleMarker({ ...options, center: geometry.coordinates, radius: 6 })];
  if (geometry.type === 'MultiPoint') return geometry.coordinates.flatMap((coordinates) => shapes(sdk, { type: 'Point', coordinates }, options));
  if (geometry.type === 'LineString') return [new sdk.Polyline({ ...options, path: geometry.coordinates })];
  if (geometry.type === 'MultiLineString') return geometry.coordinates.flatMap((coordinates) => shapes(sdk, { type: 'LineString', coordinates }, options));
  if (geometry.type === 'Polygon') return [new sdk.Polygon({ ...options, path: geometry.coordinates })];
  return geometry.coordinates.flatMap((coordinates) => shapes(sdk, { type: 'Polygon', coordinates }, options));
}
const base = { strokeColor: '#2a78d6', fillColor: '#2a78d6', strokeWeight: 2, fillOpacity: .12, strokeOpacity: 1, bubble: false };
const draftStyle = { ...base, strokeColor: '#ea6734', fillColor: '#ea6734', strokeStyle: 'dashed' };

export function AmapMapViewer({
  geoJson,
  initialState,
  onStateChange,
  featureStyle,
  popupFields,
  featureKey,
  initialBounds,
  viewRequest,
  onViewRequestApplied,
  sessionId,
  basemap,
  fitData = true,
  showScale = true,
  showProperties = true,
  className,
  fullCanvas = false,
  actionRef,
  onFinishDrawing,
  deleteMode = false,
  onDeleteFeature,
  selectedKeys,
  onSendFeature,
}: MapViewerProps) {
  const host = useRef<HTMLDivElement>(null), snapshot = useRef<MapPreviewState>({ ...initialState });
  const change = useRef(onStateChange); change.current = onStateChange;
  const finishCallback = useRef(onFinishDrawing); finishCallback.current = onFinishDrawing;
  const applied = useRef(onViewRequestApplied); applied.current = onViewRequestApplied;
  const deleteModeRef = useRef(deleteMode); deleteModeRef.current = deleteMode;
  const onDeleteFeatureRef = useRef(onDeleteFeature); onDeleteFeatureRef.current = onDeleteFeature;
  const onSendFeatureRef = useRef(onSendFeature); onSendFeatureRef.current = onSendFeature;
  const [engine, setEngine] = useState<{ sdk: AmapSdk; map: AmapInstance; isActive: () => boolean } | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const coordinatesRef = useRef<HTMLDivElement>(null);
  const coordinatesNonFullRef = useRef<HTMLDivElement>(null);
  const srCoordinatesRef = useRef<HTMLParagraphElement>(null);
  const [mode, setMode] = useState<MapMode>(initialState?.mode ?? 'pan'), modeRef = useRef<MapMode>(initialState?.mode ?? 'pan');
  const [points, setPoints] = useState<Position[]>(initialState?.points ?? []), pointsRef = useRef<Position[]>(initialState?.points ?? []);
  const [geometry, setGeometry] = useState<Geometry | null>(initialState?.geometry ?? null);
  const pointsApproximate = useRef(initialState?.pointsApproximate ?? false), geometryApproximate = useRef(initialState?.geometryApproximate ?? false);
  const [selectedIndex, setSelectedIndex] = useState<number | null>(initialState?.selectedIndex ?? null), [selectedKey, setSelectedKey] = useState<string | null>(initialState?.selectedKey ?? null);
  const [resultsVisible, setResultsVisible] = useState(initialState?.resultsVisible !== false), [annotationsVisible, setAnnotationsVisible] = useState(initialState?.annotationsVisible !== false);
  const overlays = useRef<AmapOverlay[][]>([]), capture = useRef<(event: AmapEvent) => void>(() => {});
  const features = useMemo(() => {
    const value = geoJson as FeatureCollection | Feature | Geometry;
    return value.type === 'FeatureCollection' ? value.features : value.type === 'Feature' ? [value] : [{ type: 'Feature', properties: {}, geometry: value } as Feature];
  }, [geoJson]);
  const selectionIndex = selectedKey && featureKey ? features.findIndex((feature, index) => featureKey(feature, index) === selectedKey) : selectedIndex;
  const selected = selectionIndex !== null && selectionIndex >= 0 ? features[selectionIndex] : null;
  const updatePoints = (value: Position[], approximate = value.length > 0) => { pointsApproximate.current = approximate; pointsRef.current = value; setPoints(value); };
  snapshot.current = { ...snapshot.current, mode, points, geometry, pointsApproximate: !!points.length && pointsApproximate.current,
    geometryApproximate: !!geometry && geometryApproximate.current, selectedIndex, selectedKey, resultsVisible, annotationsVisible };
  useEffect(() => { change.current?.({ ...snapshot.current }); }, [mode, points, geometry, selectedIndex, selectedKey, resultsVisible, annotationsVisible]);
  useEffect(() => {
    if (initialState?.mode && initialState.mode !== modeRef.current) changeMode(initialState.mode);
  }, [initialState?.mode]);
  useEffect(() => {
    if (initialState?.geometry === null && geometry !== null) {
      setGeometry(null); geometryApproximate.current = false;
    }
  }, [initialState?.geometry]);
  useEffect(() => {
    if (initialState?.points && initialState.points.length === 0 && points.length > 0) {
      updatePoints([]);
    }
  }, [initialState?.points]);

  const fit = () => {
    if (overlays.current.flat().length) engine?.map.setFitView(overlays.current.flat(), true, [24, 24, 24, 24], 17);
    else engine?.map.setZoomAndCenter(2, [0, 0], true);
  };
  const popVertex = () => {
    if (pointsRef.current.length > 1) {
      const next = popDrawingPoint(pointsRef.current);
      updatePoints(next);
    } else if (pointsRef.current.length === 1) {
      clear();
      changeMode('pan');
    }
  };
  const finish = () => {
    if (modeRef.current === 'polygon' && isPolygonSelfIntersecting(pointsRef.current)) {
      setError('多边形边界自相交，无法闭合；请调整或撤销顶点。');
      return;
    }
    if (modeRef.current === 'path' && isPathSelfIntersecting(pointsRef.current)) {
      setError('折线自相交，无法完成绘制；请调整或撤销顶点。');
      return;
    }
    const value = finishDrawing(modeRef.current, pointsRef.current);
    if (value) {
      const approximate = pointsApproximate.current;
      geometryApproximate.current = approximate;
      setGeometry(value);
      changeMode('pan');
      setError(null);
      finishCallback.current?.(value, approximate);
    }
  };
  const clear = () => {
    updatePoints([]); geometryApproximate.current = false; setGeometry(null); setError(null);
  };
  useEffect(() => {
    if (actionRef) {
      actionRef.current = { fit, finish, clear, setMode: changeMode, popVertex };
    }
    return () => { if (actionRef) actionRef.current = null; };
  }, [engine, mode, points, geometry]);

  useEffect(() => {
    let active = true, instance: AmapInstance | null = null, expires: ReturnType<typeof setTimeout> | null = null;
    let remember: (() => void) | null = null;
    let mouseRafId: number | null = null;
    const listeners: Array<{ name: string; handler: (event: AmapEvent) => void }> = [];
    const listen = (map: AmapInstance, name: string, handler: (event: AmapEvent) => void) => { map.on(name, handler); listeners.push({ name, handler }); };
    const controller = new AbortController(); setError(null); setEngine(null); setReady(false);
    const stop = () => {
      if (mouseRafId !== null) {
        cancelAnimationFrame(mouseRafId);
        mouseRafId = null;
      }
      if (expires !== null) clearTimeout(expires); expires = null;
      if (instance) {
        remember?.();
        listeners.forEach(({ name, handler }) => instance?.off(name, handler)); listeners.length = 0;
        instance.destroy(); instance = null;
      }
      if (active) { setEngine(null); setReady(false); }
    };
    const fail = (message: string) => { if (active) { setError(message); stop(); } };
    const resourceError = (event: Event) => {
      const target = event.target;
      if (target instanceof HTMLScriptElement && sessionId && basemap?.revision && target.src.includes(`/api/map-amap/${sessionId}/${basemap.provider}/${basemap.revision}/_AMapService/`)) fail('高德SDK只读代理请求失败或不受支持，已销毁地图；不会自动重试或换源。');
    };
    window.addEventListener('error', resourceError, true);
    const start = async () => {
      try {
        if (!sessionId || !usableBasemap(basemap) || basemap.renderer !== 'amap') throw new Error('尚未明确授权高德官方SDK；不会加载任何高德资源。');
        const prefix = `/api/map-amap/${encodeURIComponent(sessionId)}/${basemap.provider}/${basemap.revision}`;
        const launch = parseAmapLaunch(await apiRequest(`${prefix}/launch`, { signal: controller.signal }), sessionId, basemap.provider, basemap.revision);
        if (!active) return;
        if (launch.expires_at * 1000 <= Date.now()) throw new Error('高德授权已过期，未加载SDK。');
        const sdk = await loadAmap(launch);
        if (!active || controller.signal.aborted) return;
        if (launch.expires_at * 1000 <= Date.now()) throw new Error('高德授权在SDK加载期间已过期，未创建地图。');
        const center = snapshot.current.center ?? [0, 0];
        const map = new sdk.Map(host.current!, { center: wgsToGcj([center[1], center[0]]), zoom: Math.min(18, snapshot.current.zoom ?? 2), zooms: [2, 18],
          viewMode: '2D', pitch: 0, rotation: 0, resizeEnable: true, animateEnable: false, jogEnable: false,
          ...(basemap.provider === 'amap-imagery' ? { layers: [new sdk.TileLayer.Satellite(), new sdk.TileLayer.RoadNet()] } : {}) });
        instance = map;
        if (showScale && sdk.Scale) map.addControl(new sdk.Scale());
        remember = () => {
          if (!instance) return;
          try {
            const center = map.getCenter(), point = gcjToWgs([center.getLng(), center.getLat()]);
            let extent: [number, number, number, number] | null = null;
            try {
              const bounds = map.getBounds(), southWest = bounds.getSouthWest(), northEast = bounds.getNorthEast();
              const south = gcjToWgs([southWest.getLng(), southWest.getLat()]), north = gcjToWgs([northEast.getLng(), northEast.getLat()]);
              if (south[0] < north[0] && south[1] < north[1]) extent = [south[0], south[1], north[0], north[1]];
            } catch { extent = null; }
            snapshot.current = { ...snapshot.current, center: [point[1], point[0]], zoom: map.getZoom(), bounds: extent };
            change.current?.({ ...snapshot.current });
          } catch { /* ignored */ }
        };
        remember();
        listen(map, 'moveend', remember); listen(map, 'zoomend', remember);
        listen(map, 'complete', () => { if (active) setReady(true); });
        listen(map, 'error', () => fail('高德官方SDK报告错误，已停止当前地图；不会自动重试或换源。'));
        let pendingLngLat: AmapPoint | null = null;
        const handleMouseMove = (event: AmapEvent) => {
          if (!event.lnglat) return;
          pendingLngLat = event.lnglat;
          if (mouseRafId !== null) return;
          mouseRafId = requestAnimationFrame(() => {
            mouseRafId = null;
            if (!pendingLngLat) return;
            try {
              const point = gcjToWgs([pendingLngLat.getLng(), pendingLngLat.getLat()]);
              const text = `经度 ${point[0].toFixed(5)} · 纬度 ${point[1].toFixed(5)}（WGS84）`;
              if (coordinatesRef.current) coordinatesRef.current.textContent = text;
              if (coordinatesNonFullRef.current) coordinatesNonFullRef.current.textContent = text;
              if (srCoordinatesRef.current) srCoordinatesRef.current.textContent = text;
            } catch {
              const text = '坐标超出转换范围';
              if (coordinatesRef.current) coordinatesRef.current.textContent = text;
              if (coordinatesNonFullRef.current) coordinatesNonFullRef.current.textContent = text;
              if (srCoordinatesRef.current) srCoordinatesRef.current.textContent = text;
            }
          });
        };
        listen(map, 'mousemove', handleMouseMove);
        listen(map, 'rightclick', () => {
          if (modeRef.current === 'pan') return;
          const count = pointsRef.current.length;
          if (modeRef.current === 'polygon') {
            if (count >= 3) {
              if (isPolygonSelfIntersecting(pointsRef.current)) {
                setError('多边形边界自相交，无法闭合；请调整或撤销顶点。');
                return;
              }
              finish();
            } else {
              clear();
              changeMode('pan');
            }
          } else if (modeRef.current === 'path') {
            if (count >= 2) {
              if (isPathSelfIntersecting(pointsRef.current)) {
                setError('折线自相交，无法完成绘制；请调整或撤销顶点。');
                return;
              }
              finish();
            } else {
              clear();
              changeMode('pan');
            }
          } else if (modeRef.current === 'point') {
            if (count >= 1) finish();
            else { clear(); changeMode('pan'); }
          }
        });
        const handled = new WeakSet<Event>();
        capture.current = (event: AmapEvent) => {
          if (modeRef.current === 'pan' || pointsRef.current.length >= 2000 || !event.lnglat) return;
          const origin = event.originEvent;
          if (origin) { if (handled.has(origin)) return; handled.add(origin); }
          try {
            const point = gcjToWgs([event.lnglat.getLng(), event.lnglat.getLat()]);
            const next = appendDrawingPoint(modeRef.current, pointsRef.current, point);
            updatePoints(next, true);
            if (modeRef.current === 'path' && isPathSelfIntersecting(next)) {
              setError('折线发生自相交，无法完成绘制；请调整或撤销顶点。');
            } else if (modeRef.current === 'polygon' && isPolygonSelfIntersecting(next)) {
              setError('多边形发生自相交，无法闭合；请调整或撤销顶点。');
            } else {
              setError(null);
            }
          } catch { setError('点击坐标高德逆转换未通过；未记录点。'); }
        };
        listen(map, 'click', (event) => capture.current(event));
        expires = setTimeout(() => fail('高德会话授权已过期，已销毁地图；请明确重新授权。已交付的公开Key/脚本不能收回。'), Math.max(1000, launch.expires_at * 1000 - Date.now()));
        setEngine({ sdk, map, isActive: () => active && !!instance && !(instance as AmapInstance & { destroyed?: boolean }).destroyed });
      } catch (cause) { fail(cause instanceof Error ? cause.message : '高德地图初始化失败。'); }
    };
    void start();
    return () => { active = false; window.removeEventListener('error', resourceError, true); controller.abort(); stop(); };
  }, [sessionId, basemap?.provider, basemap?.revision]);

  useEffect(() => {
    if (!engine || !viewRequest) return;
    const { map } = engine, center = wgsToGcj([viewRequest.center[1], viewRequest.center[0]]);
    map.setZoomAndCenter(viewRequest.zoom, center, true);
    applied.current?.(viewRequest.revision);
  }, [engine, viewRequest]);

  useEffect(() => {
    if (!engine) return;
    const { sdk, map } = engine, entries: AmapOverlay[][] = [];
    const handlers: Array<[AmapOverlay, (event: AmapEvent) => void]> = [];
    try {
      features.forEach((feature, index) => {
        const key = (feature as any).__mapKey ?? (featureKey?.(feature, index) ?? String(index));
        const isSelected = selectedKeys ? selectedKeys.includes(key) : selectionIndex === index;
        const style = featureStyle?.(feature), visible = style?.opacity !== 0;
        const options = { ...base, ...(style ? { strokeColor: style.color ?? base.strokeColor, fillColor: style.fillColor ?? style.color ?? base.fillColor,
          strokeWeight: style.weight ?? 2, strokeOpacity: style.opacity ?? 1, fillOpacity: style.fillOpacity ?? .12, ...(style.dashArray ? { strokeStyle: 'dashed' } : {}) } : {}),
          ...(isSelected ? { strokeColor: '#ea6734', fillColor: '#ea6734', strokeWeight: 3 } : {}) };
        if (feature.geometry?.type === 'Point' || feature.geometry?.type === 'MultiPoint') options.fillOpacity = style?.fillOpacity ?? .8;
        const items = feature.geometry ? shapes(sdk, displayGeometry(feature.geometry), options) : [];
        if (feature.geometry?.type === 'LineString' || feature.geometry?.type === 'MultiLineString') {
          const hitItems = shapes(sdk, displayGeometry(feature.geometry), { ...options, strokeWeight: 18, strokeOpacity: 0 });
          items.push(...hitItems);
        }
        entries.push(items);
        items.forEach((item) => {
          const handler = (event: AmapEvent) => {
            if (!engine.isActive()) return;
            if (deleteModeRef.current) {
              if (key && onDeleteFeatureRef.current) {
                onDeleteFeatureRef.current(key);
              }
              return;
            }
            if (modeRef.current !== 'pan') capture.current(event);
            else {
              const origin = event.originEvent as MouseEvent | undefined;
              const isCtrl = Boolean(origin?.ctrlKey || origin?.metaKey);
              setSelectedIndex(index);
              setSelectedKey(key);
              change.current?.({ ...snapshot.current, selectedKey: key, selectedIndex: index, isMultiSelect: isCtrl });
            }
          };
          item.on('click', handler); handlers.push([item, handler]);
          item.on('mouseover', () => {
            if (deleteModeRef.current && (item as any).setOptions) {
              (item as any).setOptions({ strokeColor: '#ef4444', fillColor: '#ef4444' });
            }
          });
          item.on('mouseout', () => {
            if (deleteModeRef.current && (item as any).setOptions) {
              (item as any).setOptions({ strokeColor: options.strokeColor, fillColor: options.fillColor });
            }
          });
        });
        if (resultsVisible && visible) map.add(items);
      });
      overlays.current = entries;
      if (!snapshot.current.center && !initialBounds && fitData && entries.flat().length) map.setFitView(entries.flat(), true, [24, 24, 24, 24], 17);
    } catch { map.remove(entries.flat()); entries.length = 0; overlays.current = []; setError('几何无法近似显示到高德，已整层拒绝显示；WGS84原件未改变。'); }
    return () => {
      if (engine.isActive()) {
        handlers.forEach(([item, handler]) => item.off('click', handler));
        const flat = entries.flat();
        map.remove(flat);
        flat.forEach((item) => {
          try { (item as any).destroy?.(); } catch { /* ignore */ }
        });
      }
      overlays.current = [];
    };
  }, [engine, features, featureStyle, featureKey, selectionIndex, resultsVisible, selectedKeys]);

  useEffect(() => {
    if (!engine) return;
    const { sdk, map } = engine, items: AmapOverlay[] = [];
    try {
      const isPathCrossing = modeRef.current === 'path' && isPathSelfIntersecting(points);
      const isPolyCrossing = modeRef.current === 'polygon' && isPolygonSelfIntersecting(points);
      const activeDraftStyle = isPathCrossing || isPolyCrossing
        ? { ...draftStyle, strokeColor: '#ef4444', fillColor: '#ef4444' }
        : draftStyle;

      points.forEach((point) => items.push(...shapes(sdk, { type: 'Point', coordinates: wgsToGcj(point) }, activeDraftStyle)));
      if (points.length > 1) items.push(...shapes(sdk, displayGeometry({ type: 'LineString', coordinates: points }), activeDraftStyle));
      if (geometry && annotationsVisible) items.push(...shapes(sdk, displayGeometry(geometry), draftStyle));
      map.add(items);
    } catch { setError('临时选区显示转换未通过；不会改变原选区。'); }
    return () => {
      if (engine.isActive()) {
        map.remove(items);
        items.forEach((item) => {
          try { (item as any).destroy?.(); } catch { /* ignore */ }
        });
      }
    };
  }, [engine, points, geometry, annotationsVisible]);

  const changeMode = (value: MapMode) => { modeRef.current = value; setMode(value); updatePoints([]); engine?.map.setStatus({ doubleClickZoom: value === 'pan' }); };
  const fields = selected ? popupFields?.(selected) : null;

  if (fullCanvas) {
    return (
      <section className="relative h-full w-full overflow-hidden" data-library="amap" data-library-version="2.0" data-display-crs="GCJ02" data-sdk-state={engine ? ready ? 'complete' : 'created' : error ? 'failed' : 'loading'}>
        <ErrorNotice message={error} />
        <div ref={host} className={className ?? "h-full w-full"} aria-label="GeoJSON结果地图" />
        <div ref={coordinatesRef} className="pointer-events-none absolute bottom-3 left-1/2 -translate-x-1/2 z-[400] rounded-full bg-background/90 px-3 py-1 text-xs shadow-md border backdrop-blur text-foreground tabular-nums select-none">
          移动鼠标查看WGS84近似经纬度
        </div>
        <div className="sr-only">
          <Select value={mode} onValueChange={(value) => changeMode(value as MapMode)}>
            <SelectTrigger aria-label="地图模式"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="pan">浏览地图</SelectItem>
              <SelectItem value="point">标记点</SelectItem>
              <SelectItem value="polygon">多边形选区</SelectItem>
              <SelectItem value="path">绘制路径</SelectItem>
            </SelectContent>
          </Select>
          <Button onClick={fit}>适合视图</Button>
          <Button disabled={points.length < minimumPoints[mode]} onClick={finish}>完成绘制</Button>
          <Button onClick={clear}>清除临时选区</Button>
        </div>
      </section>
    );
  }

  return (
    <section className="space-y-3" data-library="amap" data-library-version="2.0" data-display-crs="GCJ02" data-sdk-state={engine ? ready ? 'complete' : 'created' : error ? 'failed' : 'loading'}>
      <p className="text-xs text-muted-foreground">高德官方JSAPI 2.0 · GCJ02近似显示；科学原件/选区仍为WGS84。转换不是测绘保证，独立控制点套合尚未验收。官方SDK直接请求资源，不经过Leaflet瓦片缓存/并发队列。</p>
      <ErrorNotice message={error} />
      <div className="flex flex-wrap gap-2">
        <Select value={mode} onValueChange={(value) => changeMode(value as MapMode)}>
          <SelectTrigger className="h-8 w-32 text-xs" aria-label="地图模式"><SelectValue /></SelectTrigger>
          <SelectContent>
            {([['pan', '浏览地图'], ['point', '标记点'], ['rectangle', '矩形选区'], ['polygon', '多边形选区'], ['path', '绘制路径']] as const).map(([id, label]) => (
              <SelectItem key={id} value={id}>{label}</SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button size="sm" variant="outline" disabled={!engine} onClick={fit}>适合视图</Button>
        <Button size="sm" variant="outline" disabled={!engine || points.length < minimumPoints[mode]} onClick={finish}>完成绘制</Button>
        <Button size="sm" variant="outline" onClick={clear}>清除临时选区</Button>
        <Button size="sm" variant="outline" disabled={!geometry} onClick={() => { if (geometry) downloadBlob(new Blob([JSON.stringify({ type: 'FeatureCollection', features: [{ type: 'Feature', properties: drawingProperties('临时选区', geometryApproximate.current), geometry }] })], { type: 'application/geo+json' }), 'selection.geojson'); }}>导出选区</Button>
      </div>
      <div className="flex flex-wrap gap-3 text-xs">
        <label><input type="checkbox" checked={resultsVisible} onChange={(event) => setResultsVisible(event.target.checked)} />结果图层</label>
        <label><input type="checkbox" checked={annotationsVisible} onChange={(event) => setAnnotationsVisible(event.target.checked)} />临时选区（虚线）</label>
      </div>
      <div className="relative w-full">
        <div ref={host} className={className ?? "h-[400px] min-h-[320px] w-full rounded-lg border bg-muted"} aria-label="GeoJSON结果地图" />
        <div ref={coordinatesNonFullRef} className="pointer-events-none absolute bottom-3 left-1/2 -translate-x-1/2 z-[400] rounded-full bg-background/90 px-3 py-1 text-xs shadow-md border backdrop-blur text-foreground tabular-nums select-none">
          移动鼠标查看WGS84近似经纬度
        </div>
      </div>
      <p ref={srCoordinatesRef} className="sr-only tabular-nums">移动鼠标查看WGS84近似经纬度</p>
      <p className="text-xs">© 高德地图 · {engine ? '地图已创建；真实服务质量/控制点仍待验收' : '未创建地图或已停止'} · 缩放 {snapshot.current.zoom ?? 2}</p>
      <p role="status" aria-label="高德地图加载状态" className="text-xs text-muted-foreground">{ready ? 'SDK已报告地图资源加载完成；这不是独立控制点、使用资格或额度验证。' : engine ? '地图实例已创建，尚未收到SDK的complete加载完成事件；不能据此认定地图资源已可用。' : '尚未完成高德地图加载；未配置或失败时不会显示合成底图代替真实服务。'}</p>
      <p role="status" className="text-xs text-muted-foreground">{mode === 'pan' ? '临时绘制仅保留在当前预览，导出不等于发送或保存农事。' : `当前 ${points.length} 个点；至少 ${minimumPoints[mode]} 点后完成。`}</p>
      {showProperties && (
        <section aria-label="要素属性" className="space-y-2">
          <h3 className="text-sm font-semibold">要素属性</h3>
          {selected ? (
            <dl className="grid grid-cols-[minmax(4rem,1fr)_3fr] gap-2 text-xs">
              {Object.entries(selected.properties ?? {}).filter(([name]) => !fields || fields.includes(name)).slice(0, 50).map(([name, value]) => (
                <div key={name} className="contents"><dt className="break-all text-muted-foreground">{name}</dt><dd className="whitespace-pre-wrap break-all">{display(value).slice(0, 1000)}</dd></div>
              ))}
            </dl>
          ) : (
            <p className="text-xs text-muted-foreground">选择一个要素查看属性。</p>
          )}
        </section>
      )}
      <details className="rounded-lg border p-3">
        <summary className="cursor-pointer text-sm font-medium">要素表（{features.length}）</summary>
        <div className="mt-2 max-h-64 space-y-2 overflow-auto">
          {features.map((feature, index) => (
            <div key={index} className="flex items-start gap-2 border-b pb-2 text-xs">
              <Button size="sm" variant="outline" disabled={!engine} onClick={() => {
                changeMode('pan');
                setSelectedIndex(index);
                const key = featureKey?.(feature, index) ?? null;
                setSelectedKey(key);
                const items = overlays.current[index];
                if (items?.length) engine?.map.setFitView(items, true, [24, 24, 24, 24], 17);
              }}>{String(feature.id ?? index + 1)}</Button>
              <span className="min-w-0 break-all">{feature.geometry?.type ?? '空几何'} · {JSON.stringify(feature.properties ?? {}).slice(0, 300)}</span>
            </div>
          ))}
        </div>
      </details>
    </section>
  );
}
