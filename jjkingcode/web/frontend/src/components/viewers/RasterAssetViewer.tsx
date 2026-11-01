import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FeatureCollection } from 'geojson';
import type { LatLngBoundsExpression } from 'leaflet';
import type { PreviewTab } from '@/types/preview';
import type { MapPreviewState } from '@/types/preview';
import type { RasterInfo, RasterPointInfo } from '@/generated/protocol';
import { apiRequest } from '@/lib/api';
import { parseRasterPoint } from '@/lib/previews';
import { useChatStore } from '@/store/useChatStore';
import { RasterInfoPanel } from '@/components/viewers/RasterInfoPanel';
import { MapViewer } from '@/components/viewers/MapViewer';
import { BasemapControls } from '@/components/workbench/BasemapControls';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { ErrorNotice, display } from '@/components/Feedback';

const integerRanges: Record<string, [number, number]> = {
  uint8: [0, 255], int8: [-128, 127], uint16: [0, 65535], int16: [-32768, 32767],
  uint32: [0, 4294967295], int32: [-2147483648, 2147483647],
};

const EMPTY_FEATURE_COLLECTION: FeatureCollection = { type: 'FeatureCollection', features: [] };

function defaultRange(info: RasterInfo, index: number): [string, string] {
  const band = info.bands[index - 1];
  const limits = integerRanges[band?.dtype];
  if (!band || !limits) return ['', ''];
  const a = limits[0] * band.scale + band.offset, b = limits[1] * band.scale + band.offset;
  return Number.isFinite(a) && Number.isFinite(b) && a < b ? [String(a), String(b)] : ['', ''];
}

export function RasterAssetViewer({ target, initialState, onStateChange }: {
  target: Pick<PreviewTab, 'id' | 'source' | 'sha256'> & { sha256: string };
  initialState?: MapPreviewState;
  onStateChange?: (state: MapPreviewState) => void;
}) {
  const sessionId = useChatStore((state) => state.activeSessionId);
  const identity = useChatStore((state) => state.identityVersion);
  const [basemap, setBasemap] = useState<Parameters<typeof MapViewer>[0]['basemap']>(null);
  const [info, setInfo] = useState<RasterInfo | null>(null);
  const initialized = useRef('');
  const receiveInfo = useCallback((value: RasterInfo) => {
    setInfo(value);
    const key = `${value.asset_id}:${value.sha256}`;
    if (initialized.current === key) return;
    initialized.current = key;
    setBand('1'); setRange(defaultRange(value, 1));
    if (value.bands.length >= 3) setRgbBands('1,2,3');
  }, []);
  const [mode, setMode] = useState<'singleband' | 'rgb'>('singleband');
  const [band, setBand] = useState('1');
  const [range, setRange] = useState<[string, string]>(['', '']);
  const [palette, setPalette] = useState('viridis');
  const [rgbBands, setRgbBands] = useState('1,2,3');
  const [tileReload, setTileReload] = useState<string | null>(null);
  useEffect(() => { setBasemap(null); setInfo(null); initialized.current = ''; }, [target.id, target.sha256, identity]);
  const base = target.source === 'artifact' ? `/api/artifacts/${encodeURIComponent(target.id)}`
    : `/api/data-assets/${encodeURIComponent(target.id)}`;
  const bounds = info?.bounds_wgs84;
  const initialBounds: LatLngBoundsExpression | undefined = bounds && bounds[0] >= -180 && bounds[2] <= 180
    && bounds[1] >= -90 && bounds[3] <= 90 && bounds[0] < bounds[2] && bounds[1] < bounds[3]
    ? [[bounds[1], bounds[0]], [bounds[3], bounds[2]]] : undefined;
  const rendering = useMemo(() => {
    const query = new URLSearchParams({ sha256: target.sha256 });
    if (mode === 'singleband') {
      const low = Number(range[0]), high = Number(range[1]);
      if (!Number.isFinite(low) || !Number.isFinite(high) || low >= high || !/^\d+$/.test(band)) return null;
      query.set('mode', mode); query.set('band', band); query.set('vmin', String(low)); query.set('vmax', String(high)); query.set('palette', palette);
    } else {
      const values = rgbBands.split(',').map((value) => value.trim());
      if (values.length !== 3 || values.some((value) => !/^\d+$/.test(value)) || new Set(values).size !== 3) return null;
      query.set('mode', mode); query.set('bands', values.join(','));
    }
    return { url: `${base}/raster-tiles/{z}/{x}/{y}.png?${query}`, params: query };
  }, [base, target.sha256, mode, band, range, palette, rgbBands]);
  const rasterLayers = useMemo(() => !info?.crs || !rendering || basemap?.renderer === 'amap' ? [] : [
    { id: 'raster-preview', url: tileReload ? `${rendering.url}&reload=${tileReload}` : rendering.url, opacity: 1, zIndex: 300 },
  ], [info?.crs, rendering, basemap?.renderer, tileReload]);
  const [point, setPoint] = useState<RasterPointInfo | null>(null);
  const [pointError, setPointError] = useState<string | null>(null);
  const pointRequest = useRef<AbortController | null>(null);
  useEffect(() => () => pointRequest.current?.abort(), [target.id, target.sha256, identity]);
  const queryPoint = useCallback((longitude: number, latitude: number) => {
    if (!info?.crs || !rendering || basemap?.renderer === 'amap') return;
    pointRequest.current?.abort();
    const controller = new AbortController(); pointRequest.current = controller;
    setPoint(null); setPointError(null);
    const params = new URLSearchParams({ sha256: target.sha256, longitude: String(longitude), latitude: String(latitude) });
    void apiRequest<unknown>(`${base}/raster-point?${params}`, { signal: controller.signal }).then(parseRasterPoint).then((value) => {
      if (value.asset_id !== target.id || value.sha256 !== target.sha256 || value.longitude !== longitude || value.latitude !== latitude)
        throw new Error('像元查询响应的资产版本或坐标不匹配，已拒绝显示。');
      if (!controller.signal.aborted) setPoint(value);
    }).catch((error) => { if (!controller.signal.aborted) setPointError(error instanceof Error ? error.message : '像元查询失败。'); });
  }, [info?.crs, rendering, basemap?.renderer, base, target.id, target.sha256]);
  const changeBand = (value: string) => { setBand(value); if (info && /^\d+$/.test(value)) setRange(defaultRange(info, Number(value))); };
  return <section className="min-w-0 space-y-3" aria-label="GeoTIFF地图预览">
    {sessionId && <BasemapControls sid={sessionId} selected={basemap ?? null} onSelect={setBasemap} preferred="none" />}
    <div className="flex flex-wrap items-end gap-2 rounded border p-3 text-xs">
      <label className="space-y-1">渲染方式<select className="block rounded border bg-background p-2" value={mode} onChange={(event) => setMode(event.target.value as 'singleband' | 'rgb')}>
        <option value="singleband">单波段</option><option value="rgb" disabled={(info?.bands.length ?? 0) < 3}>RGB</option>
      </select></label>
      {mode === 'singleband' ? <>
        <label className="space-y-1">波段<select className="block rounded border bg-background p-2" value={band} onChange={(event) => changeBand(event.target.value)}>
          {(info?.bands ?? []).map((item) => <option key={item.index} value={item.index}>波段 {item.index} · {item.dtype} · {item.unit || '无单位'}</option>)}
        </select></label>
        <label className="space-y-1">显示最小值<input className="block w-28 rounded border bg-background p-2" type="number" step="any" value={range[0]} onChange={(event) => setRange(([_, high]) => [event.target.value, high])} /></label>
        <label className="space-y-1">显示最大值<input className="block w-28 rounded border bg-background p-2" type="number" step="any" value={range[1]} onChange={(event) => setRange(([low]) => [low, event.target.value])} /></label>
        <label className="space-y-1">色带<select className="block rounded border bg-background p-2" value={palette} onChange={(event) => setPalette(event.target.value)}>
          {['viridis', 'RdYlGn', 'terrain', 'hot', 'gray'].map((item) => <option key={item}>{item}</option>)}
        </select></label>
      </> : <label className="space-y-1">RGB波段<input className="block w-32 rounded border bg-background p-2" value={rgbBands} onChange={(event) => setRgbBands(event.target.value)} aria-label="RGB波段，以逗号分隔" /></label>}
      <Button size="sm" variant="outline" disabled={!rendering} onClick={() => {
        pointRequest.current?.abort(); setPoint(null); setPointError(null);
        setTileReload(crypto.getRandomValues(new Uint32Array(4)).join('-'));
      }}>刷新图层</Button>
    </div>
    {mode === 'singleband' && <p className="text-xs text-muted-foreground">输入范围直接用于渲染；整数波段初始范围按数据类型全量取值，不估算数据分位数。瓦片使用nearest重采样，点查显示文件原值与scale/offset换算值。</p>}
    {basemap?.renderer === 'amap' && <p role="status" className="text-xs text-muted-foreground">高德SDK renderer 暂不支持GeoTIFF瓦片；请选择Leaflet底图或关闭高德来源。</p>}
    {info && !info.crs && <p role="status" className="text-xs text-amber-700">文件未声明CRS；不猜坐标系，不请求栅格瓦片或像元值。</p>}
    {info && !initialBounds && <p role="status" className="text-xs text-muted-foreground">无法得到有限WGS84显示范围；可手动浏览地图，但不会猜测位置。</p>}
    <RasterInfoPanel source={{ kind: target.source, assetId: target.id, sha256: target.sha256 }} onInfo={receiveInfo} />
    <ErrorNotice message={pointError} />
    {point && <section className="space-y-2 rounded border p-3 text-xs" aria-label="栅格像元查询结果">
      <h3 className="font-semibold">像元查询 · {info?.filename}</h3>
      {point.inside ? <>
        <p>WGS84 {point.longitude}, {point.latitude} · 列 {point.column}，行 {point.row} · {point.crs}</p>
        <div className="overflow-x-auto"><table className="w-full text-left"><thead><tr><th>波段</th><th>原值</th><th>物理值</th><th>单位</th></tr></thead><tbody>
          {point.bands.map((item) => <tr key={item.band} className="border-t"><td>{item.band}</td><td>{item.is_nodata ? 'NoData' : display(item.raw_value)}</td><td>{item.is_nodata ? '—' : display(item.physical_value)}</td><td>{item.unit || '—'}</td></tr>)}
        </tbody></table></div>
      </> : <p>该坐标位于栅格范围之外。</p>}
    </section>}
    {info?.crs && <MapViewer geoJson={EMPTY_FEATURE_COLLECTION} sessionId={sessionId ?? undefined} basemap={basemap ?? null}
      initialState={initialState} onStateChange={onStateChange} initialBounds={initialBounds} fitData={false} showScale showProperties={false}
      rasterLayers={rasterLayers} onRasterClick={queryPoint} />}
  </section>;
}
