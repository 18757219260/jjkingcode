import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Feature, FeatureCollection, Geometry, Position } from 'geojson';
import type { MapPreviewState } from '@/types/preview';
import { apiRequest } from '@/lib/api';
import { usableBasemap } from '@/lib/gis';
import { createLocationLabel } from '@/lib/mapLocation';
import { loadAmap, parseAmapLaunch, type AmapEvent, type AmapInstance, type AmapOverlay, type AmapPoint, type AmapSdk } from '@/lib/amapSdk';
import { AMAP_SATELLITE_DATA_ZOOMS, MAX_MAP_ZOOM, resolveAgriParcelStyle } from '@/lib/mapConstants';
import type { LatLngBoundsExpression } from 'leaflet';
import { computeBoundsCenterAndZoom, computeFeatureLabelPoint, computeGeoJsonCenterAndZoom, displayGeometry, formatPolygonCanvasLabel, gcjToWgs, wgsToGcj } from '@/lib/mapCoordinates';
import { appendDrawingPoint, drawingProperties, finishDrawing, isPathSelfIntersecting, isPolygonSelfIntersecting, minimumPoints, popDrawingPoint, type MapMode } from '@/lib/mapDrawing';
import { isOpenRingSelfIntersecting } from '@/lib/parcelGeometryEdit';
import { ErrorNotice, display, downloadBlob } from '@/components/Feedback';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { MapViewerProps } from './MapViewer';

function toLngLat(sdk: AmapSdk, lng: number, lat: number): AmapPoint {
  if (typeof (sdk as any).LngLat === 'function') {
    return new (sdk as any).LngLat(lng, lat);
  }
  return { getLng: () => lng, getLat: () => lat };
}

function resolveBoundsCenterZoom(bounds: LatLngBoundsExpression | undefined): { center: [number, number]; zoom: number } | null {
  if (!bounds || !Array.isArray(bounds) || bounds.length !== 2) return null;
  const minLat = Number((bounds as number[][])[0]?.[0]);
  const minLng = Number((bounds as number[][])[0]?.[1]);
  const maxLat = Number((bounds as number[][])[1]?.[0]);
  const maxLng = Number((bounds as number[][])[1]?.[1]);
  return computeBoundsCenterAndZoom([minLng, minLat, maxLng, maxLat]);
}

function computeCombinedRasterCenterZoom(
  rasters: MapViewerProps['rasterLayers'],
): { center: [number, number]; zoom: number } | null {
  const valid = (rasters ?? []).filter(
    (r) => r.bounds && r.bounds.every(Number.isFinite) && r.bounds[0] < r.bounds[2] && r.bounds[1] < r.bounds[3],
  );
  if (!valid.length) return null;
  let minLng = Infinity, maxLng = -Infinity, minLat = Infinity, maxLat = -Infinity;
  for (const r of valid) {
    const b = r.bounds!;
    if (b[0] < minLng) minLng = b[0];
    if (b[2] > maxLng) maxLng = b[2];
    if (b[1] < minLat) minLat = b[1];
    if (b[3] > maxLat) maxLat = b[3];
  }
  return computeBoundsCenterAndZoom([minLng, minLat, maxLng, maxLat]);
}

const TRANSPARENT_TILE_DATA_URL =
  'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=';
const AMAP_TILE_BOUNDS_PAD_DEG = 0.002;

function withGcj02Datum(url: string): string {
  if (!/\/(raster|vector)-tiles\//.test(url) || /[?&]datum=/.test(url)) return url;
  return `${url}${url.includes('?') ? '&' : '?'}datum=gcj02`;
}

function toGcjBounds(bounds?: [number, number, number, number] | null): [number, number, number, number] | null {
  if (
    !bounds ||
    bounds.length !== 4 ||
    !bounds.every(Number.isFinite) ||
    bounds[0] < -180 ||
    bounds[2] > 180 ||
    bounds[1] < -90 ||
    bounds[3] > 90 ||
    bounds[0] >= bounds[2] ||
    bounds[1] >= bounds[3]
  ) {
    return null;
  }
  try {
    const corners: [number, number][] = [
      [bounds[0], bounds[1]],
      [bounds[0], bounds[3]],
      [bounds[2], bounds[1]],
      [bounds[2], bounds[3]],
    ];
    let minLng = Infinity;
    let minLat = Infinity;
    let maxLng = -Infinity;
    let maxLat = -Infinity;
    for (const pt of corners) {
      const gcj = wgsToGcj(pt);
      if (gcj[0] < minLng) minLng = gcj[0];
      if (gcj[0] > maxLng) maxLng = gcj[0];
      if (gcj[1] < minLat) minLat = gcj[1];
      if (gcj[1] > maxLat) maxLat = gcj[1];
    }
    return [minLng, minLat, maxLng, maxLat];
  } catch {
    return null;
  }
}

function tileIntersectsBounds(x: number, y: number, z: number, gcjBounds: [number, number, number, number]): boolean {
  const n = 2 ** z;
  if (!Number.isFinite(z) || z < 0 || x < 0 || y < 0 || x >= n || y >= n) return false;
  const tileWest = (x / n) * 360 - 180;
  const tileEast = ((x + 1) / n) * 360 - 180;
  const tileNorth = (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / n))) * 180) / Math.PI;
  const tileSouth = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 1)) / n))) * 180) / Math.PI;
  return !(
    tileEast < gcjBounds[0] - AMAP_TILE_BOUNDS_PAD_DEG ||
    tileWest > gcjBounds[2] + AMAP_TILE_BOUNDS_PAD_DEG ||
    tileNorth < gcjBounds[1] - AMAP_TILE_BOUNDS_PAD_DEG ||
    tileSouth > gcjBounds[3] + AMAP_TILE_BOUNDS_PAD_DEG
  );
}

function createAmapOverlayTileLayer(
  sdk: AmapSdk,
  opts: { url: string; opacity: number; zIndex?: number; bounds?: [number, number, number, number] | null },
) {
  const gcjBounds = toGcjBounds(opts.bounds);
  const getTile = (x: number, y: number, z: number) => {
    if (gcjBounds && !tileIntersectsBounds(x, y, z, gcjBounds)) return TRANSPARENT_TILE_DATA_URL;
    return opts.url.replace('{z}', String(z)).replace('{x}', String(x)).replace('{y}', String(y));
  };
  return new sdk.TileLayer({
    getTileUrl: getTile,
    tileUrl: opts.url,
    opacity: opts.opacity,
    zIndex: opts.zIndex ?? 130,
    zooms: [2, MAX_MAP_ZOOM],
    dataZooms: [2, MAX_MAP_ZOOM],
    tileSize: 256,
    detectRetina: false,
  });
}

function getContainerPoint(map: AmapInstance, lnglat: AmapPoint | [number, number]): { x: number; y: number } | null {
  try {
    if (typeof (map as any).lngLatToContainer === 'function') {
      const p = (map as any).lngLatToContainer(lnglat);
      return { x: typeof p.getX === 'function' ? p.getX() : p.x, y: typeof p.getY === 'function' ? p.getY() : p.y };
    }
    if (typeof (map as any).lnglatToPixel === 'function') {
      const p = (map as any).lnglatToPixel(lnglat);
      return { x: typeof p.getX === 'function' ? p.getX() : p.x, y: typeof p.getY === 'function' ? p.getY() : p.y };
    }
  } catch {
    // ignore
  }
  return null;
}

function shapes(sdk: AmapSdk, geometry: Geometry, options: Record<string, unknown>): AmapOverlay[] {
  if (geometry.type === 'GeometryCollection') return geometry.geometries.flatMap((item) => shapes(sdk, item, options));
  if (geometry.type === 'Point') return [new sdk.CircleMarker({ cursor: 'pointer', ...options, center: geometry.coordinates, radius: (options.radius as number) ?? 5 })];
  if (geometry.type === 'MultiPoint') return geometry.coordinates.flatMap((coordinates) => shapes(sdk, { type: 'Point', coordinates }, options));
  if (geometry.type === 'LineString') return [new sdk.Polyline({ cursor: 'pointer', ...options, path: geometry.coordinates })];
  if (geometry.type === 'MultiLineString') return geometry.coordinates.flatMap((coordinates) => shapes(sdk, { type: 'LineString', coordinates }, options));
  if (geometry.type === 'Polygon') return [new sdk.Polygon({ cursor: 'pointer', ...options, path: geometry.coordinates })];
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
  onSelectFeature,
  onClearSelection,
  selectedKeys,
  onSendFeature,
  location,
  readOnly = false,
  drawingVisible,
  rasterLayers,
  onRasterClick,
  editingParcel = null,
  overlapHighlights = null,
  onError,
}: MapViewerProps) {
  const host = useRef<HTMLDivElement>(null), snapshot = useRef<MapPreviewState>({ ...initialState });
  const change = useRef(onStateChange); change.current = onStateChange;
  const finishCallback = useRef(onFinishDrawing); finishCallback.current = onFinishDrawing;
  const applied = useRef(onViewRequestApplied); applied.current = onViewRequestApplied;
  const deleteModeRef = useRef(deleteMode); deleteModeRef.current = deleteMode;
  const onDeleteFeatureRef = useRef(onDeleteFeature); onDeleteFeatureRef.current = onDeleteFeature;
  const onSelectFeatureRef = useRef(onSelectFeature); onSelectFeatureRef.current = onSelectFeature;
  const onClearSelectionRef = useRef(onClearSelection); onClearSelectionRef.current = onClearSelection;
  const selectedKeysRef = useRef(selectedKeys); selectedKeysRef.current = selectedKeys;
  const onRasterClickRef = useRef(onRasterClick); onRasterClickRef.current = onRasterClick;
  const onSendFeatureRef = useRef(onSendFeature); onSendFeatureRef.current = onSendFeature;
  const ctrlPressed = useRef(false);
  const pointerModifierRef = useRef(false);
  const pointerModifierTsRef = useRef(0);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Control' || e.key === 'Meta' || e.key === 'Shift' || e.ctrlKey || e.metaKey || e.shiftKey) {
        ctrlPressed.current = true;
      }
    };
    const handleKeyUp = (e: KeyboardEvent) => {
      if (!e.ctrlKey && !e.metaKey && !e.shiftKey) {
        ctrlPressed.current = false;
      }
    };
    const handleMouseDown = (e: MouseEvent) => {
      const held = Boolean(e.ctrlKey || e.metaKey || e.shiftKey);
      pointerModifierRef.current = held;
      pointerModifierTsRef.current = Date.now();
      if (held) ctrlPressed.current = true;
    };
    const handleBlur = (e: FocusEvent) => {
      if (e.target === window) {
        ctrlPressed.current = false;
        pointerModifierRef.current = false;
      }
    };
    window.addEventListener('keydown', handleKeyDown, true);
    window.addEventListener('keyup', handleKeyUp, true);
    window.addEventListener('mousedown', handleMouseDown, true);
    window.addEventListener('blur', handleBlur, false);
    return () => {
      window.removeEventListener('keydown', handleKeyDown, true);
      window.removeEventListener('keyup', handleKeyUp, true);
      window.removeEventListener('mousedown', handleMouseDown, true);
      window.removeEventListener('blur', handleBlur, false);
    };
  }, []);

  const [localSelectedKeys, setLocalSelectedKeys] = useState<string[]>([]);
  const [tableOpen, setTableOpen] = useState(false);
  const activeSelectedKeys = selectedKeys ?? localSelectedKeys;

  const liveLineRef = useRef<AmapOverlay | null>(null);
  const livePolyRef = useRef<AmapOverlay | null>(null);
  const liveHaloRef = useRef<AmapOverlay | null>(null);
  const snappedToStart = useRef(false);
  const handledOriginEvents = useRef(new WeakSet<Event>());

  const [engine, setEngine] = useState<{ sdk: AmapSdk; map: AmapInstance; isActive: () => boolean } | null>(null);

  const hideLiveGuides = useCallback(() => {
    liveLineRef.current?.hide?.();
    livePolyRef.current?.hide?.();
    liveHaloRef.current?.hide?.();
    snappedToStart.current = false;
  }, []);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  const reportError = useCallback((message: string | null) => {
    setError(message);
    onErrorRef.current?.(message);
  }, []);
  const coordinatesRef = useRef<HTMLDivElement>(null);
  const coordinatesNonFullRef = useRef<HTMLDivElement>(null);
  const srCoordinatesRef = useRef<HTMLParagraphElement>(null);
  const [mode, setMode] = useState<MapMode>(initialState?.mode ?? 'pan'), modeRef = useRef<MapMode>(initialState?.mode ?? 'pan');
  const [points, setPoints] = useState<Position[]>(initialState?.points ?? []), pointsRef = useRef<Position[]>(initialState?.points ?? []);
  const undonePointsRef = useRef<Position[]>([]);
  const editingParcelRef = useRef(editingParcel);
  editingParcelRef.current = editingParcel;
  const lastEmittedPointsRef = useRef<Position[] | undefined>(initialState?.points);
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
  const updatePoints = (value: Position[], approximate = value.length > 0) => {
    pointsApproximate.current = approximate;
    if (value.length === 0 && pointsRef.current.length === 0) return;
    pointsRef.current = value;
    setPoints(value);
  };
  snapshot.current = { ...snapshot.current, mode, points, geometry, pointsApproximate: !!points.length && pointsApproximate.current,
    geometryApproximate: !!geometry && geometryApproximate.current, selectedIndex, selectedKey, resultsVisible, annotationsVisible };
  useEffect(() => {
    lastEmittedPointsRef.current = snapshot.current.points;
    change.current?.({ ...snapshot.current });
  }, [mode, points, geometry, selectedIndex, selectedKey, resultsVisible, annotationsVisible]);
  useEffect(() => {
    if (drawingVisible !== undefined) {
      setAnnotationsVisible(drawingVisible);
    }
  }, [drawingVisible]);
  useEffect(() => {
    if (initialState?.mode && initialState.mode !== modeRef.current) changeMode(initialState.mode);
  }, [initialState?.mode]);
  useEffect(() => {
    if (initialState?.geometry === null && geometry !== null) {
      setGeometry(null); geometryApproximate.current = false;
    }
  }, [initialState?.geometry]);
  useEffect(() => {
    if (
      initialState?.points &&
      initialState.points.length === 0 &&
      pointsRef.current.length > 0 &&
      initialState.points !== lastEmittedPointsRef.current
    ) {
      updatePoints([]);
      hideLiveGuides();
    }
  }, [initialState?.points, hideLiveGuides]);

  const fit = () => {
    if (overlays.current.flat().length) {
      engine?.map.setFitView(overlays.current.flat(), true, [24, 24, 24, 24], 17);
      return;
    }
    const target = computeCombinedRasterCenterZoom(rasterLayers) ?? resolveBoundsCenterZoom(initialBounds);
    if (target) {
      engine?.map.setZoomAndCenter(Math.min(MAX_MAP_ZOOM, target.zoom), wgsToGcj([target.center[1], target.center[0]]), true);
    } else {
      engine?.map.setZoomAndCenter(2, [0, 0], true);
    }
  };
  const popVertex = () => {
    hideLiveGuides();
    if (pointsRef.current.length > 0) {
      const removed = pointsRef.current[pointsRef.current.length - 1];
      undonePointsRef.current = [...undonePointsRef.current, removed];
    }
    if (pointsRef.current.length > 1) {
      const next = popDrawingPoint(pointsRef.current);
      updatePoints(next);
      reportError(null);
    } else if (pointsRef.current.length === 1) {
      updatePoints([], false);
      reportError(null);
    }
  };
  const redoVertex = () => {
    if (undonePointsRef.current.length === 0) return;
    hideLiveGuides();
    const restored = undonePointsRef.current[undonePointsRef.current.length - 1];
    undonePointsRef.current = undonePointsRef.current.slice(0, -1);
    const next = appendDrawingPoint(modeRef.current, pointsRef.current, restored);
    updatePoints(next, true);
    if (modeRef.current === 'path' && isPathSelfIntersecting(next)) {
      reportError('折线不能交叉，请调整或撤回顶点。');
    } else if (modeRef.current === 'polygon' && isPolygonSelfIntersecting(next)) {
      reportError('边界不能交叉，请调整或撤回顶点。');
    } else {
      reportError(null);
    }
  };
  const finish = () => {
    hideLiveGuides();
    if (modeRef.current === 'polygon' && isPolygonSelfIntersecting(pointsRef.current)) {
      reportError('边界不能交叉，请调整或撤回顶点。');
      return;
    }
    if (modeRef.current === 'path' && isPathSelfIntersecting(pointsRef.current)) {
      reportError('折线不能交叉，请调整或撤回顶点。');
      return;
    }
    const value = finishDrawing(modeRef.current, pointsRef.current);
    if (value) {
      const approximate = pointsApproximate.current;
      geometryApproximate.current = approximate;
      undonePointsRef.current = [];
      setGeometry(value);
      changeMode('pan');
      reportError(null);
      finishCallback.current?.(value, approximate);
    }
  };
  const clear = () => {
    hideLiveGuides();
    undonePointsRef.current = [];
    updatePoints([]); geometryApproximate.current = false; setGeometry(null); reportError(null);
  };
  const zoomIn = () => {
    if (!engine || !engine.isActive()) return;
    const c = engine.map.getCenter();
    const z = engine.map.getZoom();
    if (Number.isFinite(z)) engine.map.setZoomAndCenter(Math.min(MAX_MAP_ZOOM, z + 1), [c.getLng(), c.getLat()], false);
  };
  const zoomOut = () => {
    if (!engine || !engine.isActive()) return;
    const c = engine.map.getCenter();
    const z = engine.map.getZoom();
    if (Number.isFinite(z)) engine.map.setZoomAndCenter(Math.max(2, z - 1), [c.getLng(), c.getLat()], false);
  };
  useEffect(() => {
    if (actionRef) {
      actionRef.current = { fit, finish, clear, setMode: changeMode, popVertex, redoVertex, zoomIn, zoomOut };
    }
    return () => { if (actionRef) actionRef.current = null; };
  }, [engine, mode, points, geometry]);

  useEffect(() => {
    let active = true, instance: AmapInstance | null = null, expires: ReturnType<typeof setTimeout> | null = null;
    let remember: (() => void) | null = null;
    let mouseRafId: number | null = null;
    const listeners: Array<{ name: string; handler: (event: AmapEvent) => void }> = [];
    const listen = (map: AmapInstance, name: string, handler: (event: AmapEvent) => void) => { map.on(name, handler); listeners.push({ name, handler }); };
    const controller = new AbortController(); reportError(null); setEngine(null); setReady(false);
    const stop = () => {
      if (mouseRafId !== null) {
        cancelAnimationFrame(mouseRafId);
        mouseRafId = null;
      }
      hideLiveGuides();
      if (expires !== null) clearTimeout(expires); expires = null;
      if (livePolyRef.current) {
        try { (livePolyRef.current as any).destroy?.(); } catch { /* ignore */ }
        livePolyRef.current = null;
      }
      if (liveLineRef.current) {
        try { (liveLineRef.current as any).destroy?.(); } catch { /* ignore */ }
        liveLineRef.current = null;
      }
      if (liveHaloRef.current) {
        try { (liveHaloRef.current as any).destroy?.(); } catch { /* ignore */ }
        liveHaloRef.current = null;
      }
      for (const [, item] of activeRasterMap.current.entries()) {
        try {
          if (typeof item.layer.setMap === 'function') {
            item.layer.setMap(null);
          }
        } catch { /* ignore */ }
      }
      activeRasterMap.current.clear();
      if (instance) {
        remember?.();
        listeners.forEach(({ name, handler }) => instance?.off(name, handler)); listeners.length = 0;
        instance.destroy(); instance = null;
      }
      setEngine(null); setReady(false);
    };
    const fail = (message: string) => { if (active) { reportError(message); stop(); } };
    const resourceError = (event: Event) => {
      const target = event.target;
      if (target instanceof HTMLScriptElement && sessionId && basemap?.revision && target.src.includes(`/api/map-amap/${sessionId}/${basemap.provider}/${basemap.revision}/_AMapService/`)) fail('高德地图加载失败，请刷新重试。');
    };
    window.addEventListener('error', resourceError, true);
    const start = async () => {
      try {
        if (!sessionId || !usableBasemap(basemap) || basemap.renderer !== 'amap') throw new Error('高德地图未启用，无法加载。');
        const prefix = `/api/map-amap/${encodeURIComponent(sessionId)}/${basemap.provider}/${basemap.revision}`;
        const launch = parseAmapLaunch(await apiRequest(`${prefix}/launch`, { signal: controller.signal }), sessionId, basemap.provider, basemap.revision);
        if (!active) return;
        if (launch.expires_at * 1000 <= Date.now()) throw new Error('高德地图授权已过期，请刷新重试。');
        const sdk = await loadAmap(launch);
        if (!active || controller.signal.aborted) return;
        if (launch.expires_at * 1000 <= Date.now()) throw new Error('高德地图授权已过期，请刷新重试。');
        const autoFit = !snapshot.current.center
          ? (
              resolveBoundsCenterZoom(initialBounds)
              ?? (fitData && geoJson ? computeGeoJsonCenterAndZoom(geoJson as FeatureCollection | Feature | Geometry) : null)
              ?? computeCombinedRasterCenterZoom(rasterLayers)
            )
          : null;
        const center = snapshot.current.center ?? autoFit?.center ?? [0, 0];
        const initZoom = Math.min(MAX_MAP_ZOOM, snapshot.current.zoom ?? autoFit?.zoom ?? 2);
        const map = new sdk.Map(host.current!, { center: wgsToGcj([center[1], center[0]]), zoom: initZoom, zooms: [2, MAX_MAP_ZOOM],
          viewMode: '2D', pitch: 0, rotation: 0, resizeEnable: true, animateEnable: false, jogEnable: false,
          ...(basemap.provider === 'amap-imagery' ? { layers: [new sdk.TileLayer.Satellite({ zooms: [2, MAX_MAP_ZOOM], dataZooms: AMAP_SATELLITE_DATA_ZOOMS }), new sdk.TileLayer.RoadNet({ zooms: [2, MAX_MAP_ZOOM], dataZooms: AMAP_SATELLITE_DATA_ZOOMS })] } : {}) });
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
        listen(map, 'error', () => fail('高德地图出错，请刷新页面。'));

        const ensureLiveGuides = () => {
          if (liveLineRef.current) return;
          const liveLine = new sdk.Polyline({
            path: [],
            strokeColor: '#f97316',
            strokeWeight: 1.5,
            strokeStyle: 'dashed',
            zIndex: 135,
            bubble: true,
          });
          const livePoly = new sdk.Polygon({
            path: [],
            strokeColor: '#38bdf8',
            strokeWeight: 1.5,
            strokeStyle: 'dashed',
            fillColor: '#38bdf8',
            fillOpacity: 0.22,
            zIndex: 130,
            bubble: true,
          });
          const liveHalo = new sdk.CircleMarker({
            center: [0, 0],
            radius: 10,
            strokeColor: '#0284c7',
            strokeWeight: 3,
            fillColor: '#38bdf8',
            fillOpacity: 0.85,
            zIndex: 140,
            cursor: 'pointer',
            bubble: true,
          });

          liveLine.on('click', (e: AmapEvent) => capture.current(e));
          livePoly.on('click', (e: AmapEvent) => capture.current(e));
          liveHalo.on('click', (e: AmapEvent) => capture.current(e));

          liveLine.hide?.();
          livePoly.hide?.();
          liveHalo.hide?.();

          liveLineRef.current = liveLine;
          livePolyRef.current = livePoly;
          liveHaloRef.current = liveHalo;

          map.add([livePoly, liveLine, liveHalo]);
        };

        listen(map, 'mouseout', () => { hideLiveGuides(); });

        let pendingLngLat: AmapPoint | null = null;
        const handleMouseMove = (event: AmapEvent) => {
          if (!event.lnglat) return;
          pendingLngLat = event.lnglat;
          if (mouseRafId !== null) return;
          mouseRafId = requestAnimationFrame(() => {
            mouseRafId = null;
            if (!pendingLngLat) return;
            try {
              const curLng = pendingLngLat.getLng();
              const curLat = pendingLngLat.getLat();
              const point = gcjToWgs([curLng, curLat]);
              const text = `经度 ${point[0].toFixed(5)} · 纬度 ${point[1].toFixed(5)}（WGS84）`;
              if (coordinatesRef.current) coordinatesRef.current.textContent = text;
              if (coordinatesNonFullRef.current) coordinatesNonFullRef.current.textContent = text;
              if (srCoordinatesRef.current) srCoordinatesRef.current.textContent = text;

              if (
                (modeRef.current !== 'polygon' && modeRef.current !== 'path' && modeRef.current !== 'rectangle') ||
                pointsRef.current.length === 0
              ) {
                hideLiveGuides();
                return;
              }

              ensureLiveGuides();

              const pts = pointsRef.current;
              const lastPt = pts[pts.length - 1];
              const lastGcj = wgsToGcj(lastPt);
              const curGcj: [number, number] = [curLng, curLat];
              const curWgs = point;

              if (modeRef.current === 'rectangle') {
                if (pts.length !== 1) {
                  hideLiveGuides();
                  return;
                }
                snappedToStart.current = false;
                liveHaloRef.current?.hide?.();
                liveLineRef.current?.hide?.();
                if (Math.abs(pts[0][0] - curWgs[0]) > 1e-9 || Math.abs(pts[0][1] - curWgs[1]) > 1e-9) {
                  const rect = finishDrawing('rectangle', [pts[0], curWgs]);
                  if (rect?.type === 'Polygon') {
                    const gcjRing = rect.coordinates[0].map((coord) => wgsToGcj(coord));
                    livePolyRef.current?.setPath?.(gcjRing);
                    livePolyRef.current?.setOptions?.({
                      strokeColor: '#ea6734',
                      fillColor: '#38bdf8',
                      fillOpacity: 0.22,
                      strokeWeight: 2,
                      strokeStyle: 'dashed',
                    });
                    livePolyRef.current?.show?.();
                    return;
                  }
                }
                livePolyRef.current?.hide?.();
                return;
              }

              // Auto snap to start vertex for polygon when points >= 3
              if (modeRef.current === 'polygon' && pts.length >= 3) {
                const startGcj = wgsToGcj(pts[0]);
                const p1 = getContainerPoint(map, toLngLat(sdk, startGcj[0], startGcj[1]));
                const p2 = getContainerPoint(map, pendingLngLat);
                let isSnap = false;
                if (p1 && p2) {
                  isSnap = Math.hypot(p1.x - p2.x, p1.y - p2.y) < 25;
                } else {
                  isSnap = Math.hypot(curLng - startGcj[0], curLat - startGcj[1]) < 0.0005;
                }

                if (isSnap) {
                  snappedToStart.current = true;
                  const willCross = isPolygonSelfIntersecting(pts);
                  const snapColor = willCross ? '#ef4444' : '#0284c7';
                  const snapFill = willCross ? '#f87171' : '#38bdf8';

                  liveHaloRef.current?.setCenter?.(startGcj);
                  liveHaloRef.current?.setOptions?.({
                    strokeColor: snapColor,
                    fillColor: snapFill,
                    radius: 10,
                  });
                  liveHaloRef.current?.show?.();

                  liveLineRef.current?.setPath?.([lastGcj, startGcj]);
                  liveLineRef.current?.setOptions?.({
                    strokeColor: snapColor,
                    strokeWeight: 1.5,
                    strokeStyle: 'dashed',
                  });
                  liveLineRef.current?.show?.();

                  const closingPath = [...pts.map((p) => wgsToGcj(p)), startGcj];
                  livePolyRef.current?.setPath?.(closingPath);
                  livePolyRef.current?.setOptions?.({
                    strokeColor: snapColor,
                    fillColor: snapFill,
                    fillOpacity: 0.25,
                    strokeWeight: 1.5,
                    strokeStyle: 'dashed',
                  });
                  livePolyRef.current?.show?.();
                  return;
                }
              }

              snappedToStart.current = false;
              liveHaloRef.current?.hide?.();

              const candidateWgs: Position[] = [...pts, curWgs];
              const isCrossing =
                modeRef.current === 'polygon'
                  ? candidateWgs.length >= 4 && isPolygonSelfIntersecting(candidateWgs)
                  : modeRef.current === 'path' && candidateWgs.length >= 3 && isPathSelfIntersecting(candidateWgs);
              const guideColor = isCrossing ? '#ef4444' : '#f97316';

              liveLineRef.current?.setPath?.([lastGcj, curGcj]);
              liveLineRef.current?.setOptions?.({
                strokeColor: guideColor,
                strokeWeight: 1.5,
                strokeStyle: 'dashed',
              });
              liveLineRef.current?.show?.();

              if (modeRef.current === 'polygon' && pts.length >= 2) {
                const previewPath = [...pts.map((p) => wgsToGcj(p)), curGcj];
                livePolyRef.current?.setPath?.(previewPath);
                livePolyRef.current?.setOptions?.({
                  strokeColor: isCrossing ? '#ef4444' : '#38bdf8',
                  fillColor: isCrossing ? '#ef4444' : '#38bdf8',
                  fillOpacity: isCrossing ? 0.28 : 0.22,
                  strokeWeight: 1.5,
                  strokeStyle: 'dashed',
                });
                livePolyRef.current?.show?.();
              } else {
                livePolyRef.current?.hide?.();
              }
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
                reportError('边界不能交叉，请调整或撤回顶点。');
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
                reportError('折线不能交叉，请调整或撤回顶点。');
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
          } else if (modeRef.current === 'rectangle') {
            if (count >= 2) finish();
            else { clear(); changeMode('pan'); }
          }
        });
        const handled = new WeakSet<Event>();
        capture.current = (event: AmapEvent) => {
          if (modeRef.current === 'pan') {
            if (editingParcelRef.current && !editingParcelRef.current.hideHandles) {
              const origin = event.originEvent;
              const hitFeature = Boolean(origin && handledOriginEvents.current.has(origin));
              if (!hitFeature) {
                editingParcelRef.current.onSelectVertex?.(null);
              }
              return;
            }
            if (event.lnglat && onRasterClickRef.current) {
              try {
                const wgs = gcjToWgs([event.lnglat.getLng(), event.lnglat.getLat()]);
                onRasterClickRef.current(wgs[0], wgs[1]);
              } catch { /* ignore */ }
            }
            const origin = event.originEvent;
            const hitFeature = Boolean(origin && handledOriginEvents.current.has(origin));
            const winEvent = typeof window !== 'undefined' ? (window.event as MouseEvent | undefined) : undefined;
            const isMulti = Boolean(
              (origin as MouseEvent | undefined)?.ctrlKey ||
              (origin as MouseEvent | undefined)?.metaKey ||
              (origin as MouseEvent | undefined)?.shiftKey ||
              winEvent?.ctrlKey ||
              winEvent?.metaKey ||
              winEvent?.shiftKey ||
              ctrlPressed.current
            );
            if (!hitFeature && !isMulti) {
              if (!selectedKeysRef.current) {
                setLocalSelectedKeys([]);
              }
              setSelectedIndex(null);
              setSelectedKey(null);
              onClearSelectionRef.current?.();
            }
            return;
          }
          if (pointsRef.current.length >= 2000 || !event.lnglat) return;
          const origin = event.originEvent;
          if (origin) { if (handled.has(origin)) return; handled.add(origin); }

          let isClosing = modeRef.current === 'polygon' && pointsRef.current.length >= 3 && snappedToStart.current;
          if (!isClosing && modeRef.current === 'polygon' && pointsRef.current.length >= 3 && event.lnglat) {
            try {
              const startGcj = wgsToGcj(pointsRef.current[0]);
              const p1 = getContainerPoint(map, toLngLat(sdk, startGcj[0], startGcj[1]));
              const p2 = getContainerPoint(map, event.lnglat);
              if (p1 && p2) {
                isClosing = Math.hypot(p1.x - p2.x, p1.y - p2.y) < 25;
              } else {
                isClosing = Math.hypot(event.lnglat.getLng() - startGcj[0], event.lnglat.getLat() - startGcj[1]) < 0.0005;
              }
            } catch { /* ignore */ }
          }

          if (isClosing) {
            if (isPolygonSelfIntersecting(pointsRef.current)) {
              reportError('边界不能交叉，请调整或撤回顶点。');
              return;
            }
            hideLiveGuides();
            finish();
            return;
          }

          try {
            const point = gcjToWgs([event.lnglat.getLng(), event.lnglat.getLat()]);
            undonePointsRef.current = [];
            const next = appendDrawingPoint(modeRef.current, pointsRef.current, point);
            updatePoints(next, true);
            if (modeRef.current === 'rectangle' && next.length >= 2) {
              hideLiveGuides();
            }
            if (modeRef.current === 'point' && next.length >= 1) {
              finish();
              return;
            }
            if (modeRef.current === 'path' && isPathSelfIntersecting(next)) {
              reportError('折线不能交叉，请调整或撤回顶点。');
            } else if (modeRef.current === 'polygon' && isPolygonSelfIntersecting(next)) {
              reportError('边界不能交叉，请调整或撤回顶点。');
            } else {
              reportError(null);
            }
          } catch { reportError('坐标转换失败，未能添加顶点。'); }
        };
        listen(map, 'click', (event) => capture.current(event));
        expires = setTimeout(() => fail('高德地图授权已过期，请重新启用。'), Math.max(1000, launch.expires_at * 1000 - Date.now()));
        setEngine({ sdk, map, isActive: () => active && !!instance && !(instance as AmapInstance & { destroyed?: boolean }).destroyed });
      } catch (cause) { fail(cause instanceof Error ? cause.message : '高德地图初始化失败。'); }
    };
    void start();
    return () => { active = false; window.removeEventListener('error', resourceError, true); controller.abort(); stop(); };
  }, [sessionId, basemap?.provider, basemap?.revision]);

  useEffect(() => {
    if (!engine || !engine.isActive() || (engine.map as any)?.destroyed || !viewRequest) return;
    const { map } = engine, center = wgsToGcj([viewRequest.center[1], viewRequest.center[0]]);
    map.setZoomAndCenter(viewRequest.zoom, center, true);
    applied.current?.(viewRequest.revision);
  }, [engine, viewRequest]);

  useEffect(() => {
    if (!engine || !engine.isActive() || (engine.map as any)?.destroyed) return;
    const { sdk, map } = engine, entries: AmapOverlay[][] = [];
    const labelMarkers: AmapOverlay[] = [];
    const handlers: Array<[AmapOverlay, (event: AmapEvent) => void]> = [];
    let invalidFeatureCount = 0;
    const allowDenseLabels = features.length <= 40 || (typeof (map as any).getZoom === 'function' && (map as any).getZoom() >= 15);
    features.forEach((feature, index) => {
      try {
        const key = (feature as any).__mapKey ?? (featureKey?.(feature, index) ?? String(index));
        const customStyle = featureStyle?.(feature);
        const hasCustom = Boolean(customStyle && Object.keys(customStyle).length > 0);
        const visible = customStyle?.opacity !== 0;
        const isAgriOrigin = feature.properties?.origin === 'agri_plot';
        const agriVisual = isAgriOrigin ? resolveAgriParcelStyle(feature) : null;
        const defaultStroke = agriVisual ? agriVisual.color : base.strokeColor;
        const defaultFill = agriVisual ? agriVisual.fillColor : base.fillColor;
        const effStyle = hasCustom ? customStyle : agriVisual;
        const options = {
          ...base,
          ...(effStyle
            ? {
                strokeColor: effStyle.color ?? defaultStroke,
                fillColor: effStyle.fillColor ?? effStyle.color ?? defaultFill,
                strokeWeight: effStyle.weight ?? 2,
                strokeOpacity: (effStyle as any).opacity ?? 1,
                fillOpacity: effStyle.fillOpacity ?? (isAgriOrigin ? .2 : .12),
                ...(effStyle.dashArray ? { strokeStyle: 'dashed' } : {}),
              }
            : {
                strokeColor: defaultStroke,
                fillColor: defaultFill,
                fillOpacity: isAgriOrigin ? .2 : .12,
              }),
        };
        if (feature.geometry?.type === 'Point' || feature.geometry?.type === 'MultiPoint') options.fillOpacity = customStyle?.fillOpacity ?? .8;
        const items = feature.geometry ? shapes(sdk, displayGeometry(feature.geometry), options) : [];
        if (feature.geometry?.type === 'LineString' || feature.geometry?.type === 'MultiLineString') {
          const hitItems = shapes(sdk, displayGeometry(feature.geometry), { ...options, strokeWeight: 18, strokeOpacity: 0 });
          hitItems.forEach((h: any) => { h._isHitBuffer = true; });
          items.push(...hitItems);
        }
        if (feature.geometry?.type === 'Point' || feature.geometry?.type === 'MultiPoint') {
          const hitItems = shapes(sdk, displayGeometry(feature.geometry), {
            ...options,
            radius: 20,
            strokeWeight: 0,
            strokeOpacity: 0,
            fillOpacity: 0,
            cursor: 'pointer',
          });
          hitItems.forEach((h: any) => { h._isHitBuffer = true; });
          items.push(...hitItems);
        }
        entries.push(items);
        items.forEach((item) => {
          const handler = (event: AmapEvent) => {
            if (!engine.isActive()) return;
            const origin = (event as any).originEvent as (MouseEvent | PointerEvent) | undefined;
            if (origin && handledOriginEvents.current.has(origin)) return;
            if (origin) handledOriginEvents.current.add(origin);

            if (deleteModeRef.current) {
              if (key && onDeleteFeatureRef.current) {
                onDeleteFeatureRef.current(key);
              }
              return;
            }
            if (modeRef.current !== 'pan') capture.current(event);
            else {
              const winEvent = typeof window !== 'undefined' ? (window.event as MouseEvent | undefined) : undefined;
              const recentPointerMod = pointerModifierRef.current && Date.now() - pointerModifierTsRef.current < 1000;
              const isCtrl = Boolean(
                origin?.ctrlKey ||
                origin?.metaKey ||
                origin?.shiftKey ||
                (event as any).originalEvent?.ctrlKey ||
                (event as any).originalEvent?.metaKey ||
                (event as any).originalEvent?.shiftKey ||
                winEvent?.ctrlKey ||
                winEvent?.metaKey ||
                winEvent?.shiftKey ||
                recentPointerMod ||
                ctrlPressed.current
              );
              if (!selectedKeys) {
                setLocalSelectedKeys((prev) =>
                  isCtrl ? (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]) : [key]
                );
              }
              if (onSelectFeatureRef.current) {
                onSelectFeatureRef.current(key, isCtrl);
              }
              setSelectedIndex(index);
              setSelectedKey(key);
              lastEmittedPointsRef.current = snapshot.current.points;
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
              const restore = (item as any)._baseStyle ?? { strokeColor: options.strokeColor, fillColor: options.fillColor };
              (item as any).setOptions(restore);
            }
          });
        });
        if (resultsVisible && visible && items.length) map.add(items);

        // Render non-interactive polygon centroid label (zoom-gated when >40 features)
        if (resultsVisible && visible && allowDenseLabels && typeof (sdk as any).Marker === 'function') {
          const labelText = formatPolygonCanvasLabel(feature);
          const centerWgs = labelText ? computeFeatureLabelPoint(feature.geometry) : null;
          if (labelText && centerWgs) {
            const centerGcj = wgsToGcj(centerWgs);
            const pill = document.createElement('div');
            pill.className = 'map-polygon-centroid-label';
            pill.style.cssText = 'pointer-events:none;transform:translate(-50%,-50%);white-space:nowrap;border-radius:9999px;background:rgba(255,255,255,0.9);color:#0f172a;font-size:11px;font-weight:600;line-height:1.2;padding:2px 7px;border:1px solid rgba(15,23,42,0.18);box-shadow:0 1px 3px rgba(0,0,0,0.18);';
            pill.textContent = labelText;
            const marker = new (sdk as any).Marker({
              position: centerGcj,
              content: pill,
              zIndex: 130,
              bubble: true,
              clickable: false,
            }) as AmapOverlay;
            (marker as any)._isLabelMarker = true;
            map.add(marker);
            labelMarkers.push(marker);
          }
        }
      } catch {
        // Isolate bad feature coordinates so 1 corrupt feature never wipes out the whole farm layer!
        invalidFeatureCount += 1;
        entries.push([]);
      }
    });
    overlays.current = entries;
    if (invalidFeatureCount > 0) {
      reportError(
        entries.flat().length > 0
          ? `已自动跳过 ${invalidFeatureCount} 个坐标超限要素，其余 ${entries.filter((e) => e.length > 0).length} 个要素正常显示。`
          : '当前图层坐标超出范围，无法在高德地图中显示。',
      );
    }
    if (!initialState?.center && !initialBounds && fitData && entries.flat().length) {
      map.setFitView(entries.flat(), true, [24, 24, 24, 24], 17);
    }
    return () => {
      handlers.forEach(([item, handler]) => item.off('click', handler));
      const flat = [...entries.flat(), ...labelMarkers];
      try {
        if (engine.isActive() && !(map as any)?.destroyed) {
          map.remove(flat);
        }
      } catch { /* ignore if already destroyed */ }
      flat.forEach((item) => {
        try { (item as any).destroy?.(); } catch { /* ignore */ }
      });
      overlays.current = [];
    };
  }, [engine, features, featureStyle, featureKey, resultsVisible]);

  useEffect(() => {
    if (!engine || !overlays.current.length) return;
    features.forEach((feature, index) => {
      const key = (feature as any).__mapKey ?? (featureKey?.(feature, index) ?? String(index));
      const isSelected = activeSelectedKeys.length > 0
        ? activeSelectedKeys.includes(key)
        : (selectedKeys ? selectedKeys.includes(key) : selectionIndex === index);
      const customStyle = featureStyle?.(feature);
      const hasCustom = Boolean(customStyle && Object.keys(customStyle).length > 0);
      const isAgriOrigin = feature.properties?.origin === 'agri_plot';
      const agriVisual = isAgriOrigin ? resolveAgriParcelStyle(feature) : null;
      const effStyle = hasCustom ? customStyle : agriVisual;
      const defaultStroke = agriVisual ? agriVisual.color : base.strokeColor;
      const defaultFill = agriVisual ? agriVisual.fillColor : base.fillColor;
      const items = overlays.current[index] ?? [];
      const isPoint = feature.geometry?.type === 'Point' || feature.geometry?.type === 'MultiPoint';
      const opts = {
        strokeColor: isSelected ? '#ea6734' : (effStyle?.color ?? defaultStroke),
        fillColor: isSelected ? '#ea6734' : (effStyle?.fillColor ?? effStyle?.color ?? defaultFill),
        strokeWeight: isSelected ? 3 : (effStyle?.weight ?? 2),
        strokeOpacity: isSelected ? 1 : ((effStyle as any)?.opacity ?? 1),
        fillOpacity: isSelected ? (isPoint ? 0.9 : 0.35) : (effStyle?.fillOpacity ?? (isPoint ? 0.8 : (isAgriOrigin ? 0.2 : 0.12))),
        zIndex: isSelected ? 120 : 100,
        ...(isPoint ? { radius: isSelected ? 10 : 8 } : {}),
      };
      items.forEach((item, itemIdx) => {
        if (itemIdx > 0 && (item as any)._isHitBuffer) return;
        (item as any)._baseStyle = { strokeColor: opts.strokeColor, fillColor: opts.fillColor };
        if ((item as any).setOptions) {
          (item as any).setOptions(opts);
        }
        if (isPoint && typeof (item as any).setRadius === 'function') {
          (item as any).setRadius(isSelected ? 10 : 8);
        }
      });
    });
  }, [engine, features, featureStyle, featureKey, activeSelectedKeys, selectionIndex]);

  useEffect(() => {
    if (!engine || !engine.isActive() || (engine.map as any)?.destroyed) return;
    const { sdk, map } = engine, items: AmapOverlay[] = [];
    try {
      const isPathCrossing = modeRef.current === 'path' && isPathSelfIntersecting(points);
      const isPolyCrossing = modeRef.current === 'polygon' && isPolygonSelfIntersecting(points);
      const activeDraftStyle = isPathCrossing || isPolyCrossing
        ? { ...draftStyle, strokeColor: '#ef4444', fillColor: '#ef4444' }
        : draftStyle;

      points.forEach((point) => items.push(...shapes(sdk, { type: 'Point', coordinates: wgsToGcj(point) }, { ...activeDraftStyle, radius: 4.5, strokeWeight: 1.5 })));
      if (mode === 'rectangle' && points.length >= 2) {
        const rectGeom = finishDrawing('rectangle', points);
        if (rectGeom) {
          items.push(...shapes(sdk, displayGeometry(rectGeom), { ...activeDraftStyle, fillColor: '#38bdf8', fillOpacity: 0.22 }));
        }
      } else if (points.length > 1) {
        items.push(...shapes(sdk, displayGeometry({ type: 'LineString', coordinates: points }), activeDraftStyle));
      }
      if (geometry && annotationsVisible) items.push(...shapes(sdk, displayGeometry(geometry), draftStyle));
      items.forEach((item) => {
        item.on('click', (event: AmapEvent) => {
          if (modeRef.current !== 'pan') {
            capture.current(event);
          }
        });
      });
      map.add(items);
    } catch { reportError('选区坐标转换失败，请检查选区范围。'); }
    return () => {
      try {
        if (engine.isActive() && !(map as any)?.destroyed) {
          map.remove(items);
        }
      } catch { /* ignore if already destroyed */ }
      items.forEach((item) => {
        try { (item as any).destroy?.(); } catch { /* ignore */ }
      });
    };
  }, [engine, mode, points, geometry, annotationsVisible]);

  // Red highlight overlay for >1.0 m² confirmed parcel overlap conflicts on Amap
  useEffect(() => {
    if (!engine || !engine.isActive() || (engine.map as any)?.destroyed) return;
    if (!overlapHighlights?.features?.length) return;
    const { sdk, map } = engine;
    const ovItems: AmapOverlay[] = [];
    for (const f of overlapHighlights.features) {
      if (!f.geometry) continue;
      try {
        ovItems.push(...shapes(sdk, displayGeometry(f.geometry), {
          strokeColor: '#dc2626',
          fillColor: '#ef4444',
          strokeWeight: 3,
          strokeOpacity: 1,
          fillOpacity: 0.48,
          zIndex: 145,
        }));
      } catch { /* skip invalid */ }
    }
    if (ovItems.length) map.add(ovItems);
    return () => {
      try { if (engine.isActive() && !(map as any)?.destroyed && ovItems.length) map.remove(ovItems); } catch { /* ignore */ }
      ovItems.forEach((it) => { try { (it as any).destroy?.(); } catch { /* ignore */ } });
    };
  }, [engine, overlapHighlights]);

  // Single-parcel live GCJ-02 vertex editor handles (mounted ONLY for the 1 edited parcel)
  const editingParcelUid = editingParcel?.parcelUid ?? null;
  const editingVertices = editingParcel?.vertices ?? null;
  const editingSelectedIdx = editingParcel?.selectedVertexIdx ?? null;
  const editingHideHandles = Boolean(editingParcel?.hideHandles);

  useEffect(() => {
    if (!engine || !engine.isActive() || (engine.map as any)?.destroyed) return;
    if (!editingParcelUid || !editingVertices || editingVertices.length < 3 || typeof (engine.sdk as any).Marker !== 'function') return;
    const { sdk, map } = engine;
    const created: AmapOverlay[] = [];
    const verts = editingVertices;
    const liveCoords: [number, number][] = verts.map((v) => [v.coord[0], v.coord[1]]);
    const initialCrossing = isOpenRingSelfIntersecting(liveCoords);

    let poly: any = null;
    if (typeof (sdk as any).Polygon === 'function') {
      poly = new (sdk as any).Polygon({
        path: liveCoords,
        strokeColor: editingHideHandles ? '#2d6a4f' : initialCrossing ? '#dc2626' : '#2d6a4f',
        fillColor: editingHideHandles ? '#2d6a4f' : initialCrossing ? '#ef4444' : '#2d6a4f',
        strokeWeight: 2.5,
        fillOpacity: editingHideHandles ? 0.12 : 0.16,
        strokeStyle: 'dashed',
        zIndex: 150,
        bubble: true,
      }) as AmapOverlay;
      created.push(poly);
    }

    if (editingHideHandles) {
      if (created.length) map.add(created);
      return () => {
        try { if (engine.isActive() && !(map as any)?.destroyed && created.length) map.remove(created); } catch { /* ignore */ }
        created.forEach((it) => { try { (it as any).destroy?.(); } catch { /* ignore */ } });
      };
    }

    let rafId: number | null = null;
    const schedulePreview = (coords: [number, number][]) => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(() => {
        rafId = null;
        editingParcelRef.current?.onLivePreview?.(coords);
      });
    };

    const syncPolyVisual = (coords: [number, number][]) => {
      try {
        poly?.setPath?.(coords);
        const crossing = isOpenRingSelfIntersecting(coords);
        poly?.setOptions?.({
          strokeColor: crossing ? '#dc2626' : '#2d6a4f',
          fillColor: crossing ? '#ef4444' : '#2d6a4f',
        });
      } catch { /* ignore */ }
    };

    const readLngLat = (ev: any, marker: any, fallback: [number, number]): [number, number] => {
      const pos = ev?.lnglat ?? marker?.getPosition?.();
      const lng = typeof pos?.getLng === 'function' ? pos.getLng() : Number(pos?.lng ?? fallback[0]);
      const lat = typeof pos?.getLat === 'function' ? pos.getLat() : Number(pos?.lat ?? fallback[1]);
      return Number.isFinite(lng) && Number.isFinite(lat) ? [lng, lat] : fallback;
    };

    const isDense = verts.length > 80;
    const midMarkers: any[] = [];

    if (!isDense) {
      verts.forEach((v, idx) => {
        const next = verts[(idx + 1) % verts.length];
        const midLng = Number(((v.coord[0] + next.coord[0]) * 0.5).toFixed(7));
        const midLat = Number(((v.coord[1] + next.coord[1]) * 0.5).toFixed(7));
        const midWrap = document.createElement('div');
        midWrap.title = '拖拽拉出新顶点，或单击此处插入顶点';
        midWrap.style.cssText = 'width:22px;height:22px;display:flex;align-items:center;justify-content:center;transform:translate(-50%,-50%);cursor:copy;';
        const midDot = document.createElement('span');
        midDot.style.cssText = 'width:10px;height:10px;border-radius:50%;background:rgba(45,106,79,0.8);border:1.5px solid #ffffff;box-shadow:0 1px 3px rgba(0,0,0,0.3);display:block;';
        midWrap.appendChild(midDot);
        const midM = new (sdk as any).Marker({
          position: [midLng, midLat],
          content: midWrap,
          draggable: true,
          zIndex: 170,
        }) as any;
        let midDragged = false;
        midM.on('dragstart', () => {
          midDragged = true;
        });
        midM.on('dragging', (ev: any) => {
          const pt = readLngLat(ev, midM, [midLng, midLat]);
          const preview: [number, number][] = [
            ...liveCoords.slice(0, idx + 1),
            pt,
            ...liveCoords.slice(idx + 1),
          ];
          syncPolyVisual(preview);
          schedulePreview(preview);
        });
        midM.on('dragend', (ev: any) => {
          const pt = readLngLat(ev, midM, [midLng, midLat]);
          editingParcelRef.current?.onInsertVertex(idx, [Number(pt[0].toFixed(7)), Number(pt[1].toFixed(7))]);
        });
        midM.on('click', (ev: any) => {
          const origin = ev?.originEvent ?? ev?.originalEvent;
          if (origin) handledOriginEvents.current.add(origin);
          if (!midDragged) {
            editingParcelRef.current?.onInsertVertex(idx, [midLng, midLat]);
          }
          midDragged = false;
        });
        midMarkers.push(midM);
        created.push(midM);
      });
    }

    verts.forEach((v, idx) => {
      const isSelected = editingSelectedIdx === idx;
      const dotBg = isSelected ? '#b63b2e' : v.modified ? '#b45309' : '#ffffff';
      const dotBorder = isSelected ? '#ffffff' : v.modified ? '#ffffff' : '#2d6a4f';
      const dotSize = isSelected ? 14 : isDense ? 8 : 13;
      const dotBorderWidth = isDense && !isSelected ? 1.5 : 2.5;
      const dotRing = isSelected ? '0 0 0 2.5px rgba(182,59,46,0.45), 0 2px 6px rgba(0,0,0,0.35)' : '0 1px 3px rgba(0,0,0,0.3)';
      const wrap = document.createElement('div');
      wrap.title = '拖拽调整顶点；单击选中后按 Delete 删除；右键直接删除';
      wrap.style.cssText = `width:${isDense ? 16 : 24}px;height:${isDense ? 16 : 24}px;display:flex;align-items:center;justify-content:center;transform:translate(-50%,-50%);cursor:grab;`;
      const dot = document.createElement('span');
      dot.style.cssText = `width:${dotSize}px;height:${dotSize}px;border-radius:50%;background:${dotBg};border:${dotBorderWidth}px solid ${dotBorder};box-shadow:${dotRing};display:block;`;
      wrap.appendChild(dot);
      const m = new (sdk as any).Marker({
        position: v.coord,
        content: wrap,
        draggable: true,
        zIndex: isSelected ? 190 : 180,
      }) as any;
      m.on('dragging', (ev: any) => {
        const pt = readLngLat(ev, m, v.coord);
        liveCoords[idx] = pt;
        const n = liveCoords.length;
        const nextPt = liveCoords[(idx + 1) % n];
        const prevIdx = (idx - 1 + n) % n;
        const prevPt = liveCoords[prevIdx];
        midMarkers[idx]?.setPosition?.([(pt[0] + nextPt[0]) * 0.5, (pt[1] + nextPt[1]) * 0.5]);
        midMarkers[prevIdx]?.setPosition?.([(prevPt[0] + pt[0]) * 0.5, (prevPt[1] + pt[1]) * 0.5]);
        syncPolyVisual(liveCoords);
        schedulePreview(liveCoords.slice());
      });
      m.on('dragend', (ev: any) => {
        const pt = readLngLat(ev, m, v.coord);
        editingParcelRef.current?.onMoveVertex(idx, [Number(pt[0].toFixed(7)), Number(pt[1].toFixed(7))]);
      });
      m.on('rightclick', () => {
        if (verts.length > 3) editingParcelRef.current?.onDeleteVertex(idx);
      });
      m.on('click', (ev: any) => {
        const origin = ev?.originEvent ?? ev?.originalEvent;
        if (origin) handledOriginEvents.current.add(origin);
        if ((ev?.originEvent?.altKey || ev?.originalEvent?.altKey) && verts.length > 3) {
          editingParcelRef.current?.onDeleteVertex(idx);
          return;
        }
        editingParcelRef.current?.onSelectVertex?.(idx);
      });
      created.push(m);
    });

    if (created.length) map.add(created);
    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      try { if (engine.isActive() && !(map as any)?.destroyed && created.length) map.remove(created); } catch { /* ignore */ }
      created.forEach((it) => { try { (it as any).destroy?.(); } catch { /* ignore */ } });
    };
  }, [engine, editingParcelUid, editingVertices, editingSelectedIdx, editingHideHandles]);

  const lastFittedBoundsRef = useRef<string>('');
  useEffect(() => {
    if (!engine || !engine.isActive() || (engine.map as any)?.destroyed) return;
    if (initialState?.center) return;
    const target = resolveBoundsCenterZoom(initialBounds);
    if (!target) return;
    const serialized = JSON.stringify(initialBounds);
    if (lastFittedBoundsRef.current === serialized) return;
    lastFittedBoundsRef.current = serialized;
    engine.map.setZoomAndCenter(Math.min(MAX_MAP_ZOOM, target.zoom), wgsToGcj([target.center[1], target.center[0]]), true);
  }, [engine, initialBounds, initialState?.center]);

  const activeRasterMap = useRef<Map<string, { layer: any; url: string; boundsKey: string }>>(new Map());

  useEffect(() => {
    if (!engine || !engine.isActive() || (engine.map as any)?.destroyed) return;
    const { sdk, map } = engine;
    const currentMap = activeRasterMap.current;
    // Shift WGS84 /raster-tiles/ requests into GCJ-02 so raster aligns with AMap canvas.
    const nextRasters = (rasterLayers ?? []).map((r) => ({ ...r, url: withGcj02Datum(r.url) }));
    const nextIds = new Set(nextRasters.map((r) => r.id));

    // Remove deleted layers
    for (const [id, item] of Array.from(currentMap.entries())) {
      if (!nextIds.has(id)) {
        try {
          if (typeof item.layer.setMap === 'function') {
            item.layer.setMap(null);
          } else {
            map.remove(item.layer);
          }
        } catch { /* ignore */ }
        currentMap.delete(id);
      }
    }

    // Add or update layers
    nextRasters.forEach(({ id, url, opacity, zIndex, bounds }) => {
      const boundsKey = bounds ? bounds.join(',') : '';
      const existing = currentMap.get(id);
      if (existing) {
        if (existing.url !== url || existing.boundsKey !== boundsKey) {
          try {
            if (typeof existing.layer.setMap === 'function') {
              existing.layer.setMap(null);
            } else {
              map.remove(existing.layer);
            }
          } catch { /* ignore */ }
          const layer = createAmapOverlayTileLayer(sdk, { url, opacity, zIndex, bounds });
          if (typeof (layer as any).setMap === 'function') {
            (layer as any).setMap(map);
          }
          try {
            map.add(layer);
          } catch { /* ignore if setMap already attached */ }
          currentMap.set(id, { layer, url, boundsKey });
        } else {
          if (typeof (existing.layer as any).setOpacity === 'function') {
            (existing.layer as any).setOpacity(opacity);
          }
          if (typeof (existing.layer as any).setzIndex === 'function') {
            (existing.layer as any).setzIndex(zIndex ?? 130);
          } else if (typeof (existing.layer as any).setZIndex === 'function') {
            (existing.layer as any).setZIndex(zIndex ?? 130);
          }
        }
      } else {
        const layer = createAmapOverlayTileLayer(sdk, { url, opacity, zIndex, bounds });
        if (typeof (layer as any).setMap === 'function') {
          (layer as any).setMap(map);
        }
        try {
          map.add(layer);
        } catch { /* ignore if setMap already attached */ }
        currentMap.set(id, { layer, url, boundsKey });
      }
    });
  }, [engine, rasterLayers]);

  useEffect(() => {
    if (!engine) return;
    const { map } = engine;
    const currentMap = activeRasterMap.current;
    return () => {
      for (const [id, item] of Array.from(currentMap.entries())) {
        try {
          if (typeof item.layer.setMap === 'function') {
            item.layer.setMap(null);
          } else {
            map.remove(item.layer);
          }
        } catch { /* ignore */ }
        currentMap.delete(id);
      }
    };
  }, [engine]);

  useEffect(() => {
    if (!engine || !engine.isActive() || (engine.map as any)?.destroyed) return;
    if (!location || !Number.isFinite(location.latitude) || !Number.isFinite(location.longitude)) return;
    const { sdk, map } = engine;
    const gcjPoint = wgsToGcj([location.longitude, location.latitude]);
    const items: AmapOverlay[] = [];
    const isPoi = Boolean(location.address || (location.source === 'nominatim' && location.description !== '我的位置'));

    if (isPoi) {
      if (typeof (sdk as any).Marker === 'function') {
        const content = document.createElement('div');
        content.style.cssText = 'display:flex;flex-direction:column;align-items:center;transform:translate(-50%,-100%);pointer-events:auto;';
        const pin = document.createElement('div');
        pin.style.cssText = 'filter:drop-shadow(0 2px 4px rgba(0,0,0,0.35));';
        pin.innerHTML = `
          <svg viewBox="0 0 24 24" width="32" height="32" fill="#2563eb" stroke="#ffffff" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
            <path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/>
            <circle cx="12" cy="10" r="3" fill="#ffffff"/>
          </svg>
        `;
        content.append(createLocationLabel(location, 'marker'), pin);
        items.push(new (sdk as any).Marker({ position: gcjPoint, content, zIndex: 160 }));
      } else {
        items.push(new sdk.CircleMarker({
          center: gcjPoint,
          radius: 8,
          strokeColor: '#ffffff',
          strokeWeight: 2,
          fillColor: '#2563eb',
          fillOpacity: 0.9,
          zIndex: 150,
        }));
      }
    } else {
      // 回到我的位置：纯蓝色的点，无文字
      if (typeof (sdk as any).Marker === 'function') {
        const content = document.createElement('div');
        content.style.cssText = 'position:relative;display:flex;align-items:center;justify-content:center;width:24px;height:24px;transform:translate(-50%,-50%);pointer-events:none;';
        content.innerHTML = `
          <div style="position:absolute;width:20px;height:20px;border-radius:50%;background:rgba(37,99,235,0.3);"></div>
          <div style="width:12px;height:12px;border-radius:50%;background:#2563eb;border:2px solid #ffffff;box-shadow:0 2px 4px rgba(0,0,0,0.35);"></div>
        `;
        items.push(new (sdk as any).Marker({ position: gcjPoint, content, zIndex: 150 }));
      } else {
        items.push(new sdk.CircleMarker({
          center: gcjPoint,
          radius: 7,
          strokeColor: '#ffffff',
          strokeWeight: 2,
          fillColor: '#2563eb',
          fillOpacity: 0.95,
          zIndex: 150,
        }));
      }
    }

    map.add(items);
    return () => {
      try {
        if (engine.isActive() && !(map as any)?.destroyed) {
          map.remove(items);
        }
      } catch { /* ignore if already destroyed */ }
      items.forEach((item) => {
        try { (item as any).destroy?.(); } catch { /* ignore */ }
      });
    };
  }, [engine, location]);

  const changeMode = (value: MapMode) => {
    modeRef.current = value;
    setMode(value);
    undonePointsRef.current = [];
    updatePoints([]);
    hideLiveGuides();
    engine?.map.setStatus({ doubleClickZoom: value === 'pan' });
  };
  const fields = selected ? popupFields?.(selected) : null;

  if (fullCanvas) {
    return (
      <section className="relative h-full w-full overflow-hidden isolate" data-library="amap" data-library-version="2.0" data-display-crs="GCJ02" data-sdk-state={engine ? ready ? 'complete' : 'created' : error ? 'failed' : 'loading'}>
        <div ref={host} className={className ?? "h-full w-full"} aria-label="GeoJSON结果地图" />
        {error && !onError && (
          <div className="pointer-events-auto absolute top-14 left-3 z-[950] max-w-[min(calc(100%-4.5rem),24rem)] rounded-xl bg-card/95 shadow-xl backdrop-blur">
            <ErrorNotice message={error} onClose={() => reportError(null)} />
          </div>
        )}
        <div ref={coordinatesRef} className="pointer-events-none absolute bottom-12 left-3 z-[400] rounded-md border border-border/70 bg-card/85 px-2 py-0.5 text-[11px] text-muted-foreground shadow-xs backdrop-blur tabular-nums select-none">
          WGS84
        </div>
        <div className="sr-only">
          <Select value={mode} onValueChange={(value) => changeMode(value as MapMode)}>
            <SelectTrigger aria-label="地图模式"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="pan">浏览地图</SelectItem>
              <SelectItem value="point">标记点</SelectItem>
              <SelectItem value="rectangle">矩形选区</SelectItem>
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
    <section className="space-y-2" data-library="amap" data-library-version="2.0" data-display-crs="GCJ02" data-sdk-state={engine ? ready ? 'complete' : 'created' : error ? 'failed' : 'loading'}>
      <ErrorNotice message={error} onClose={() => reportError(null)} />
      {readOnly ? (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs text-muted-foreground">© 高德地图 · 缩放 {snapshot.current.zoom ?? 2}{!ready && (engine ? ' · 正在加载地图资源…' : ' · 地图未就绪')}</p>
          <Button size="sm" variant="outline" className="h-7 px-2.5 text-xs" disabled={!engine} onClick={fit}>适合视图</Button>
        </div>
      ) : (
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
      )}
      {!readOnly && (
        <div className="flex flex-wrap gap-3 text-xs">
          <label><input type="checkbox" checked={resultsVisible} onChange={(event) => setResultsVisible(event.target.checked)} />结果图层</label>
          <label><input type="checkbox" checked={annotationsVisible} onChange={(event) => setAnnotationsVisible(event.target.checked)} />临时选区（虚线）</label>
        </div>
      )}
      <div className="relative w-full isolate">
        <div ref={host} className={className ?? "h-[400px] min-h-[320px] w-full rounded-lg border bg-muted"} aria-label="GeoJSON结果地图" />
        <div ref={coordinatesNonFullRef} className="pointer-events-none absolute bottom-3 left-1/2 -translate-x-1/2 z-[400] rounded-full bg-background/90 px-3 py-1 text-xs shadow-md border backdrop-blur text-foreground tabular-nums select-none">
          移动鼠标查看WGS84近似经纬度
        </div>
      </div>
      <p ref={srCoordinatesRef} className="sr-only tabular-nums">移动鼠标查看WGS84近似经纬度</p>
      <p className="text-xs text-muted-foreground">© 高德地图 · 缩放 {snapshot.current.zoom ?? 2}（底图近似显示，坐标按 WGS84 保存）{!ready && (engine ? ' · 正在加载地图资源…' : ' · 地图未就绪')}</p>
      {!readOnly && mode !== 'pan' && (
        <p role="status" className="text-xs text-muted-foreground">已标记 {points.length} 个点，至少 {minimumPoints[mode]} 点可完成绘制。</p>
      )}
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
      {(!readOnly || features.length > 0) && (
        <details className="rounded-lg border p-3" open={tableOpen} onToggle={(e) => setTableOpen(e.currentTarget.open)}>
          <summary className="cursor-pointer text-sm font-medium">要素表（{features.length}）</summary>
          {tableOpen && <div className="mt-2 max-h-64 space-y-2 overflow-auto">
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
          </div>}
        </details>
      )}
    </section>
  );
}
