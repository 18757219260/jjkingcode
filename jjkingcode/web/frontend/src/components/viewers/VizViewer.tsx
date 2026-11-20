import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Feature, FeatureCollection, GeoJsonObject, Geometry } from 'geojson';
import type { LatLngBoundsExpression, PathOptions } from 'leaflet';
import type { GisProviderInfo, MapPayload, PreviewResponse, RasterInfo, RasterPointInfo, VectorLayer, VizDocument } from '@/generated/protocol';
import type { PreviewViewState } from '@/types/preview';
import { apiRequest } from '@/lib/api';
import { parsePreview, parseRasterPoint } from '@/lib/previews';
import { Button } from '@/components/ui/button';
import { ErrorNotice, Loading, display } from '@/components/Feedback';
import { ChartViewer } from './ChartViewer';
import { MapViewer } from './MapViewer';
import { RasterInfoPanel } from './RasterInfoPanel';
import { BasemapControls } from '@/components/workbench/BasemapControls';
import { useChatStore } from '@/store/useChatStore';

type Preview = Extract<PreviewResponse, { kind: 'viz' }>;
type MapDocument = Exclude<VizDocument, { kind: 'viz.chart' }>;
type TaggedFeature = Feature & { __vizLayer: string; __vizKey: string };
const annotationLayer = '\0annotations';

function asFeatures(value: GeoJsonObject): Feature[] {
  if (value.type === 'FeatureCollection') return (value as FeatureCollection).features;
  if (value.type === 'Feature') return [value as Feature];
  return [{ type: 'Feature', properties: {}, geometry: value as Geometry }];
}
function asMap(document: MapDocument): MapPayload {
  if (document.kind === 'viz.gis.map') return document.payload;
  return { title: document.payload.title, basemap: { provider: 'none' }, view: { center: null, bounds: null, zoom: 2 },
    layers: [document.payload], options: { fit_bounds: true, show_scale: true, show_properties: true }, annotations: [] };
}
function sourceKey(source: Exclude<VectorLayer['source'], { type: 'inline' | 'file' }>) {
  return `${source.type}:${source.asset_id}:${source.sha256}`;
}

export function VizViewer({ preview, view, onChange }: { preview: Preview; view: PreviewViewState; onChange: (value: Partial<PreviewViewState>) => void }) {
  const document = preview.data;
  return <section className="min-w-0 space-y-3" aria-label="声明式可视化">
    {preview.bundle_sha256 && <p className="break-all font-mono text-[10px] text-muted-foreground">依赖包 SHA-256：{preview.bundle_sha256}</p>}
    {document.kind === 'viz.chart' ? <ChartViewer artifactId={preview.asset.id} spec={document.payload}
      initialState={view.chart} onStateChange={(chart) => onChange({ chart })}
      tablePage={view.chartTablePage} onTablePageChange={(chartTablePage) => onChange({ chartTablePage })} />
      : <VizMap document={document} preview={preview} view={view} onChange={onChange} />}
    {preview.asset.source === 'artifact' && <Button size="sm" variant="outline" asChild><a href={`/api/artifacts/${encodeURIComponent(preview.asset.id)}/manifest`} download="manifest.json">下载依赖清单</a></Button>}
    {!!preview.resources.length && <details className="space-y-2 rounded-lg border p-3 text-xs"><summary>不可变依赖资源（{preview.resources.length}）</summary>
      <p className="my-2 text-muted-foreground">原.viz下载只包含原声明；依赖清单和资源分别下载。以下不是工作目录中的可变文件。</p>
      {preview.resources.map((resource) => <div key={resource.asset_id} className="space-y-1 border-t py-2">
        <a className="break-all underline" href={preview.asset.source === 'artifact'
          ? `/api/artifacts/${encodeURIComponent(preview.asset.id)}/resources/${encodeURIComponent(resource.asset_id)}/download?sha256=${resource.sha256}`
          : `/api/artifacts/${encodeURIComponent(resource.asset_id)}/download`} download>{resource.filename}</a>
        <p className="break-all font-mono text-[10px]">{resource.size_bytes} B · {resource.sha256}</p>
      </div>)}
    </details>}
  </section>;
}

function VizMap({ document, preview, view, onChange }: { document: MapDocument; preview: Preview; view: PreviewViewState; onChange: (value: Partial<PreviewViewState>) => void }) {
  const mapSpec = useMemo(() => asMap(document), [document]);
  const sid = useChatStore((state) => state.activeSessionId);
  const identity = useChatStore((state) => state.identityVersion);
  const [basemap, setBasemap] = useState<GisProviderInfo | null>(null);
  useEffect(() => { setBasemap(null); }, [sid, identity, preview.asset.id]);
  const [settings, setSettings] = useState(() => view.viz ?? { order: mapSpec.layers.map((layer) => layer.id),
    visible: Object.fromEntries(mapSpec.layers.map((layer) => [layer.id, layer.visible])),
    opacity: Object.fromEntries(mapSpec.layers.map((layer) => [layer.id, layer.opacity])) });
  const change = useRef(onChange); change.current = onChange;
  useEffect(() => { change.current({ viz: settings }); }, [settings]);
  const wanted = useMemo(() => mapSpec.layers.filter((layer): layer is VectorLayer => layer.type === 'vector')
    .flatMap((layer) => layer.source.type === 'inline' ? [] : [layer.source]), [mapSpec.layers]);
  const scope = `${preview.asset.source}:${preview.asset.id}:${preview.asset.sha256}`;
  const [loaded, setLoaded] = useState<{ scope: string; items: Map<string, GeoJsonObject>; error?: string }>({ scope: '', items: new Map() });
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      const unique = new Map<string, Exclude<VectorLayer['source'], { type: 'inline' | 'file' }>>();
      for (const source of wanted) {
        if (source.type === 'file') throw new Error('预览仍含可变文件路径，请先重新发布为不可变结果。');
        unique.set(sourceKey(source), source);
      }
      const values = await Promise.all([...unique].map(async ([key, source]) => {
        const local = source.type === 'resource';
        const resource = preview.resources.find((item) => item.asset_id === source.asset_id && item.sha256 === source.sha256);
        if (!resource) throw new Error('资源身份或版本不在当前依赖清单中。');
        const url = local ? `/api/artifacts/${encodeURIComponent(preview.asset.id)}/resources/${encodeURIComponent(source.asset_id)}/preview?sha256=${source.sha256}`
          : `/api/artifacts/${encodeURIComponent(source.asset_id)}/preview?sha256=${source.sha256}`;
        const response = parsePreview(await apiRequest<unknown>(url, { signal: controller.signal }));
        if (response.kind !== 'geojson' || response.asset.id !== source.asset_id || response.asset.sha256 !== source.sha256) throw new Error('矢量资源响应的身份、类型或版本不一致。');
        return [key, response.data as unknown as GeoJsonObject] as const;
      }));
      if (!controller.signal.aborted) setLoaded({ scope, items: new Map(values) });
    };
    void load().catch((cause) => { if (!controller.signal.aborted) setLoaded({ scope, items: new Map(), error: cause instanceof Error ? cause.message : '无法加载矢量依赖。' }); });
    return () => controller.abort();
  }, [scope, wanted, preview.resources, preview.asset.id, revision]);
  const ordered = useMemo(() => settings.order.flatMap((id) => {
    const layer = mapSpec.layers.find((item) => item.id === id); return layer ? [layer] : [];
  }), [settings.order, mapSpec.layers]);
  const styles = useMemo(() => {
    const values = new Map<string, PathOptions>();
    for (const layer of mapSpec.layers) if (layer.type === 'vector') values.set(layer.id, {
      color: layer.style.color, fillColor: layer.style.fill_color, weight: layer.style.weight,
      radius: layer.style.radius, opacity: settings.opacity[layer.id], fillOpacity: layer.style.fill_opacity * settings.opacity[layer.id],
    } as PathOptions);
    values.set(annotationLayer, { color: '#eb6834', fillColor: '#eb6834', weight: 2, fillOpacity: .12, opacity: 1 });
    return values;
  }, [mapSpec.layers, settings.opacity]);
  const collection = useMemo<FeatureCollection>(() => {
    const features: Feature[] = [];
    for (const layer of ordered) {
      if (layer.type !== 'vector' || !settings.visible[layer.id]) continue;
      const source = layer.source;
      const value = source.type === 'inline' ? source.data as unknown as GeoJsonObject
        : source.type === 'file' ? null : loaded.items.get(sourceKey(source));
      if (value) features.push(...asFeatures(value).map((feature, index) => ({ ...feature, __vizLayer: layer.id, __vizKey: `layer:${layer.id}:${index}` })));
    }
    for (const annotation of mapSpec.annotations) features.push({ type: 'Feature', properties: { name: annotation.label },
      geometry: annotation.geometry as unknown as Geometry, __vizLayer: annotationLayer, __vizKey: `annotation:${annotation.id}` } as TaggedFeature);
    return { type: 'FeatureCollection', features };
  }, [ordered, settings.visible, loaded.items, mapSpec.annotations]);
  const featureStyle = useCallback((feature: Feature | undefined) => styles.get((feature as TaggedFeature | undefined)?.__vizLayer ?? '') ?? {}, [styles]);
  const popupFields = useCallback((feature: Feature) => {
    const identifier = (feature as TaggedFeature).__vizLayer;
    const layer = mapSpec.layers.find((item) => item.id === identifier);
    return identifier === annotationLayer ? ['name'] : layer?.type === 'vector' ? layer.popup_fields : [];
  }, [mapSpec.layers]);
  const featureKey = useCallback((feature: Feature) => (feature as TaggedFeature).__vizKey, []);
  const [rasterBounds, setRasterBounds] = useState<Record<string, [number, number, number, number] | null>>({});
  const handleRasterInfo = useCallback((id: string, info: RasterInfo) => {
    if (info.bounds_wgs84 && info.bounds_wgs84.length === 4) {
      const [west, south, east, north] = info.bounds_wgs84;
      const valid =
        Number.isFinite(west) && Number.isFinite(south) && Number.isFinite(east) && Number.isFinite(north) &&
        west >= -180 && west <= 180 && east >= -180 && east <= 180 &&
        south >= -90 && south <= 90 && north >= -90 && north <= 90 &&
        west <= east && south <= north;
      setRasterBounds((prev) => {
        const cur = prev[id];
        if (cur && valid && cur[0] === west && cur[1] === south && cur[2] === east && cur[3] === north) return prev;
        if (cur === null && !valid) return prev;
        return { ...prev, [id]: valid ? [west, south, east, north] : null };
      });
    } else {
      setRasterBounds((prev) => (prev[id] === null ? prev : { ...prev, [id]: null }));
    }
  }, []);
  const handleRasterError = useCallback((id: string) => {
    setRasterBounds((prev) => (prev[id] === null ? prev : { ...prev, [id]: null }));
  }, []);
  const computedRasterBounds = useMemo<LatLngBoundsExpression | undefined>(() => {
    const validBounds = ordered
      .filter((l) => l.type === 'raster' && settings.visible[l.id] && rasterBounds[l.id])
      .map((l) => rasterBounds[l.id]!);
    if (!validBounds.length) return undefined;
    let minLat = Infinity, minLon = Infinity, maxLat = -Infinity, maxLon = -Infinity;
    for (const [west, south, east, north] of validBounds) {
      if (south < minLat) minLat = south;
      if (north > maxLat) maxLat = north;
      if (west < minLon) minLon = west;
      if (east > maxLon) maxLon = east;
    }
    return minLat <= maxLat && minLon <= maxLon ? [[minLat, minLon], [maxLat, maxLon]] : undefined;
  }, [ordered, settings.visible, rasterBounds]);
  const declaredCenter = mapSpec.view.center ? { center: [mapSpec.view.center[1], mapSpec.view.center[0]] as [number, number], zoom: mapSpec.view.zoom } : undefined;
  const initialMap = view.map
    ? { ...declaredCenter, ...view.map }
    : declaredCenter;
  const bounds = mapSpec.view.bounds;
  const initialBounds: LatLngBoundsExpression | undefined = bounds
    ? [[bounds[1], bounds[0]], [bounds[3], bounds[2]]]
    : computedRasterBounds;
  const visibleRasters = useMemo(() =>
    ordered.filter((l) => l.type === 'raster' && settings.visible[l.id] && l.source.type !== 'file'),
    [ordered, settings.visible]
  );
  const rastersWaiting = !bounds && !initialMap && visibleRasters.length > 0 &&
    !visibleRasters.every((r) => r.id in rasterBounds);
  const loading = (wanted.length > 0 && loaded.scope !== scope) || rastersWaiting;
  const rasterLayers = useMemo(() => ordered.flatMap((layer, index) => {
    if (layer.type !== 'raster' || !settings.visible[layer.id] || layer.source.type === 'file' || basemap?.renderer === 'amap') return [];
    const source = layer.source;
    const base = source.type === 'resource'
      ? `/api/artifacts/${encodeURIComponent(preview.asset.id)}/resources/${encodeURIComponent(source.asset_id)}`
      : `/api/artifacts/${encodeURIComponent(source.asset_id)}`;
    const params = new URLSearchParams({ sha256: source.sha256 });
    if (layer.rendering.mode === 'singleband') {
      params.set('mode', 'singleband'); params.set('band', String(layer.rendering.band));
      params.set('vmin', String(layer.rendering.range[0])); params.set('vmax', String(layer.rendering.range[1]));
      params.set('palette', layer.rendering.palette);
    } else if (layer.rendering.mode === 'fixed') {
      params.set('mode', 'fixed'); params.set('display', JSON.stringify(layer.rendering));
    } else { params.set('mode', 'rgb'); params.set('bands', layer.rendering.bands.join(',')); }
    return [{ id: layer.id, url: `${base}/raster-tiles/{z}/{x}/{y}.png?${params}`, opacity: settings.opacity[layer.id], zIndex: 250 + index * 5 }];
  }), [ordered, settings.visible, settings.opacity, preview.asset.id, basemap?.renderer]);
  const pointLayer = basemap?.renderer === 'amap' ? undefined : [...ordered].reverse().find((layer) =>
    layer.type === 'raster' && settings.visible[layer.id] && layer.source.type !== 'file');
  const pointRequest = useRef<AbortController | null>(null);
  const [pointInfo, setPointInfo] = useState<RasterPointInfo | null>(null);
  const [pointError, setPointError] = useState<string | null>(null);
  useEffect(() => {
    pointRequest.current?.abort(); pointRequest.current = null; setPointInfo(null); setPointError(null);
    return () => pointRequest.current?.abort();
  }, [scope, identity, pointLayer?.id]);
  const queryRasterPoint = useCallback((longitude: number, latitude: number) => {
    if (!pointLayer || pointLayer.type !== 'raster' || pointLayer.source.type === 'file') return;
    pointRequest.current?.abort();
    const controller = new AbortController(); pointRequest.current = controller;
    setPointInfo(null); setPointError(null);
    const source = pointLayer.source;
    const base = source.type === 'resource'
      ? `/api/artifacts/${encodeURIComponent(preview.asset.id)}/resources/${encodeURIComponent(source.asset_id)}/raster-point`
      : `/api/artifacts/${encodeURIComponent(source.asset_id)}/raster-point`;
    const params = new URLSearchParams({ sha256: source.sha256, longitude: String(longitude), latitude: String(latitude) });
    void apiRequest<unknown>(`${base}?${params}`, { signal: controller.signal }).then(parseRasterPoint).then((value) => {
      if (value.asset_id !== source.asset_id || value.sha256 !== source.sha256 || value.longitude !== longitude || value.latitude !== latitude)
        throw new Error('像元查询响应的资产版本或坐标不匹配，已拒绝显示。');
      if (!controller.signal.aborted) setPointInfo(value);
    }).catch((error) => {
      if (!controller.signal.aborted) setPointError(error instanceof Error ? error.message : '像元查询失败。');
    });
  }, [pointLayer, preview.asset.id]);
  const move = (index: number, delta: number) => setSettings((current) => {
    const order = [...current.order], next = index + delta;
    if (next < 0 || next >= order.length) return current;
    const layer = mapSpec.layers.find((item) => item.id === order[index]);
    const neighbor = mapSpec.layers.find((item) => item.id === order[next]);
    if (!layer || !neighbor || layer.type !== neighbor.type || layer.type === 'xyz' || layer.type === 'wms') return current;
    [order[index], order[next]] = [order[next], order[index]];
    return { ...current, order };
  });
  const canMove = (index: number, delta: number) => {
    const layer = ordered[index], neighbor = ordered[index + delta];
    return !!layer && !!neighbor && layer.type === neighbor.type && layer.type !== 'xyz' && layer.type !== 'wms';
  };
  return <div className="min-w-0 space-y-3">
    {mapSpec.title && <h3 className="break-all text-sm font-semibold">{mapSpec.title}</h3>}
    {mapSpec.basemap.provider !== 'none' && <>
      <p role="status" className="rounded border p-2 text-xs">文件声明底图 {mapSpec.basemap.provider}；未明确授权前不发网络请求，也不自动换源。</p>
      {sid && <BasemapControls sid={sid} selected={basemap} onSelect={setBasemap} preferred={mapSpec.basemap.provider} />}
    </>}
    <section className="space-y-2 rounded border p-3 text-xs" aria-label="可视化图层">
      <p className="text-muted-foreground">矢量始终叠加在栅格上方；同类图层按列表顺序绘制，后项覆盖前项。设置仅影响当前预览，不修改发布文件。</p>
      {ordered.map((layer, index) => <div key={layer.id} data-viz-layer={layer.id} className="space-y-2 border-t py-2">
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex min-w-0 flex-1 items-center gap-2"><input type="checkbox" checked={settings.visible[layer.id]} disabled={layer.type === 'xyz' || layer.type === 'wms'} aria-label={`显示图层：${layer.title || layer.id}`}
            onChange={(event) => setSettings((current) => ({ ...current, visible: { ...current.visible, [layer.id]: event.target.checked } }))} />{layer.type === 'vector' && <span aria-hidden="true" className="h-0.5 w-4 shrink-0" style={{ backgroundColor: layer.style.color }} />}<span className="break-all">{layer.title || layer.id} · {layer.type}</span></label>
          <Button size="sm" variant="ghost" disabled={!canMove(index, -1)} aria-label={`前移图层：${layer.id}`} onClick={() => move(index, -1)}>前移</Button>
          <Button size="sm" variant="ghost" disabled={!canMove(index, 1)} aria-label={`后移图层：${layer.id}`} onClick={() => move(index, 1)}>后移</Button>
        </div>
        <label className="flex flex-wrap items-center gap-2">透明度<input type="range" min="0" max="1" step="0.05" disabled={layer.type === 'xyz' || layer.type === 'wms'} value={settings.opacity[layer.id]} aria-label={`图层不透明度：${layer.id}`}
          onChange={(event) => setSettings((current) => ({ ...current, opacity: { ...current.opacity, [layer.id]: Number(event.target.value) } }))} /><span>{Math.round(settings.opacity[layer.id] * 100)}%</span></label>
        {layer.type === 'raster' && <>
          <p role="status" className="text-muted-foreground">地图瓦片使用 EPSG:3857，像元查询读取源文件原值和 scale/offset 换算值，不应用显示掩膜。{layer.rendering.mode === 'fixed'
            ? `固定显示 · ${layer.rendering.bands.length === 3 ? 'RGB' : '灰度'}波段：${layer.rendering.bands.join('/')}；范围：${layer.rendering.range.join('–')}；Gamma：${layer.rendering.gamma ?? 1}；${layer.rendering.calibration === 'none' ? '原始值' : '文件 scale/offset'}；${layer.rendering.mask ? `质量掩膜波段：${layer.rendering.mask.band}` : '未指定质量掩膜'}`
            : layer.rendering.mode === 'rgb'
              ? `兼容模式：RGB 整数满量程；波段：${layer.rendering.bands.join('/')}` : `单波段：${layer.rendering.band}；range=${layer.rendering.range.join('–')}；palette=${layer.rendering.palette}；单位：${layer.rendering.unit || '以文件元数据为准'}`}</p>
          {basemap?.renderer === 'amap' && <p role="status" className="text-muted-foreground">当前高德SDK适配器不叠加栅格瓦片；切换到Leaflet底图或关闭高德来源后查看。</p>}
          {layer.source.type !== 'file' && <RasterInfoPanel source={{ kind: layer.source.type, assetId: layer.source.asset_id,
            sha256: layer.source.sha256, ...(layer.source.type === 'resource' ? { parentId: preview.asset.id } : {}) }}
            onInfo={(info) => handleRasterInfo(layer.id, info)}
            onError={() => handleRasterError(layer.id)} />}
        </>}
        {(layer.type === 'xyz' || layer.type === 'wms') && <p role="status" className="text-muted-foreground">可信provider {layer.provider_id} 尚未接入；不会从声明拼接URL或发送外部请求。</p>}
      </div>)}
    </section>
    {basemap?.renderer === 'amap' && ordered.some((layer) => layer.type === 'raster' && settings.visible[layer.id]) &&
      <p role="status" className="text-xs text-muted-foreground">高德SDK适配器暂不支持栅格瓦片叠加；当前仅Leaflet renderer支持。</p>}
    {pointLayer && <p role="status" className="text-xs text-muted-foreground">点击地图查询最上方可见栅格“{pointLayer.title || pointLayer.id}”的真实像元值；坐标按WGS84转换，不从显示颜色估算。</p>}
    <ErrorNotice message={pointError} />
    {pointInfo && <section className="space-y-2 rounded border p-3 text-xs" aria-label="栅格像元查询结果">
      <h3 className="font-semibold">栅格像元查询 · {pointInfo.filename}</h3>
      {pointInfo.inside ? <>
        <p>WGS84 {pointInfo.longitude}, {pointInfo.latitude} · 像元列 {pointInfo.column}，行 {pointInfo.row} · {pointInfo.crs}</p>
        <div className="overflow-x-auto"><table className="w-full text-left"><thead><tr><th>波段</th><th>原值</th><th>物理值</th><th>单位</th></tr></thead><tbody>
          {pointInfo.bands.map((band) => <tr key={band.band} className="border-t"><td>{band.band}</td><td>{band.is_nodata ? 'NoData' : display(band.raw_value)}</td>
            <td>{band.is_nodata ? '—' : display(band.physical_value)}</td><td>{band.unit || '—'}</td></tr>)}
        </tbody></table></div>
      </> : <p role="status">该坐标位于栅格范围之外，没有像元值。</p>}
      <p className="break-all font-mono text-[10px] text-muted-foreground">SHA-256 {pointInfo.sha256}</p>
    </section>}
    <ErrorNotice message={loaded.scope === scope ? loaded.error : undefined} onRetry={() => { setLoaded({ scope: '', items: new Map() }); setRevision((value) => value + 1); }} />
    {loading ? <Loading text="读取并核对不可变地图资源…" /> : !loaded.error && <MapViewer readOnly geoJson={collection} sessionId={sid ?? undefined} basemap={basemap}
      initialState={initialMap} onStateChange={(map) => change.current({ map })} initialBounds={initialBounds}
      fitData={mapSpec.options.fit_bounds} showScale={mapSpec.options.show_scale} showProperties={mapSpec.options.show_properties}
      featureStyle={featureStyle} popupFields={popupFields} featureKey={featureKey} rasterLayers={rasterLayers} onRasterClick={queryRasterPoint} />}
  </div>;
}
