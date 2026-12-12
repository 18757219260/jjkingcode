import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, RefreshCw, SlidersHorizontal } from 'lucide-react';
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
import { BasemapDropdown } from '@/components/workbench/BasemapDropdown';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { ErrorNotice, display } from '@/components/Feedback';

const integerRanges: Record<string, [number, number]> = {
  uint8: [0, 255], int8: [-128, 127], uint16: [0, 65535], int16: [-32768, 32767],
  uint32: [0, 4294967295], int32: [-2147483648, 2147483647],
};

const EMPTY_FEATURE_COLLECTION: FeatureCollection = { type: 'FeatureCollection', features: [] };

function defaultRange(info: RasterInfo, index: number): [string, string] {
  const band = info.bands[index - 1];
  if (!band) return ['0', '1'];
  if (band.p2 != null && band.p98 != null && Number.isFinite(band.p2) && Number.isFinite(band.p98) && band.p2 < band.p98) {
    return [String(Number(band.p2.toPrecision(6))), String(Number(band.p98.toPrecision(6)))];
  }
  if (band.min_value != null && band.max_value != null && Number.isFinite(band.min_value) && Number.isFinite(band.max_value)) {
    if (band.min_value < band.max_value) {
      return [String(Number(band.min_value.toPrecision(6))), String(Number(band.max_value.toPrecision(6)))];
    }
    return [String(Number((band.min_value - 1).toPrecision(6))), String(Number((band.max_value + 1).toPrecision(6)))];
  }
  const limits = integerRanges[band.dtype];
  if (limits) {
    const a = limits[0] * band.scale + band.offset, b = limits[1] * band.scale + band.offset;
    if (Number.isFinite(a) && Number.isFinite(b) && a < b) return [String(a), String(b)];
  }
  return ['0', '1'];
}

export function RasterAssetViewer({ target, initialState, onStateChange, mapClassName }: {
  target: Pick<PreviewTab, 'id' | 'sha256'> & { source: PreviewTab['source'] | 'project'; sha256: string; projectPath?: string };
  initialState?: MapPreviewState;
  onStateChange?: (state: MapPreviewState) => void;
  mapClassName?: string;
}) {
  const sessionId = useChatStore((state) => state.activeSessionId);
  const identity = useChatStore((state) => state.identityVersion);
  const [basemap, setBasemap] = useState<Parameters<typeof MapViewer>[0]['basemap']>(null);
  const [info, setInfo] = useState<RasterInfo | null>(null);
  const [selectedVariable, setSelectedVariable] = useState<string | null>(null);
  const [timeIndex, setTimeIndex] = useState(0);
  const initialized = useRef('');
  const receiveInfo = useCallback((value: RasterInfo) => {
    setInfo(value);
    const activeVar = value.temporal?.selected_variable ?? '';
    const key = `${value.asset_id}:${value.sha256}:${activeVar}`;
    if (initialized.current === key) return;
    initialized.current = key;
    if (value.temporal) {
      setSelectedVariable(value.temporal.selected_variable);
      setTimeIndex(value.temporal.time_index ?? 0);
    }
    const firstValid = value.bands.find((item) => (item.valid_pixels ?? 1) > 0)?.index ?? 1;
    setBand(String(firstValid));
    setRange(defaultRange(value, firstValid));
    if (value.bands.length >= 3) setRgbBands('1,2,3');
  }, []);
  const [mode, setMode] = useState<'singleband' | 'rgb'>('singleband');
  const [band, setBand] = useState('1');
  const [range, setRange] = useState<[string, string]>(['', '']);
  const [palette, setPalette] = useState('viridis');
  const [rgbBands, setRgbBands] = useState('1,2,3');
  const [tileReload, setTileReload] = useState<string | null>(null);
  const [renderPanelOpen, setRenderPanelOpen] = useState(false);
  useEffect(() => {
    setBasemap(null);
    setInfo(null);
    setSelectedVariable(null);
    setTimeIndex(0);
    setRenderPanelOpen(false);
    initialized.current = '';
  }, [target.id, target.sha256, target.projectPath, identity]);
  const base = target.source === 'project'
    ? `/api/projects/${encodeURIComponent(target.id)}`
    : target.source === 'artifact'
    ? `/api/artifacts/${encodeURIComponent(target.id)}`
    : `/api/data-assets/${encodeURIComponent(target.id)}`;
  const bounds = info?.bounds_wgs84;
  const initialBounds: LatLngBoundsExpression | undefined = bounds && bounds[0] >= -180 && bounds[2] <= 180
    && bounds[1] >= -90 && bounds[3] <= 90 && bounds[0] < bounds[2] && bounds[1] < bounds[3]
    ? [[bounds[1], bounds[0]], [bounds[3], bounds[2]]] : undefined;
  const rendering = useMemo(() => {
    const query = target.source === 'project'
      ? new URLSearchParams({ path: target.projectPath ?? '', sha256: target.sha256 })
      : new URLSearchParams({ sha256: target.sha256 });
    const activeVar = selectedVariable ?? info?.temporal?.selected_variable;
    if (activeVar) {
      query.set('variable', activeVar);
      query.set('time_index', String(timeIndex));
    }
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
  }, [base, target.source, target.projectPath, target.sha256, selectedVariable, info?.temporal?.selected_variable, timeIndex, mode, band, range, palette, rgbBands]);
  const rasterLayers = useMemo(() => !info?.crs || !rendering ? [] : [
    {
      id: 'raster-preview',
      url: tileReload ? `${rendering.url}&reload=${tileReload}` : rendering.url,
      opacity: 1,
      zIndex: 300,
      bounds: bounds && bounds.length === 4 ? (bounds as [number, number, number, number]) : undefined,
    },
  ], [info?.crs, rendering, bounds, tileReload]);
  const [point, setPoint] = useState<RasterPointInfo | null>(null);
  const [pointError, setPointError] = useState<string | null>(null);
  const pointRequest = useRef<AbortController | null>(null);
  useEffect(() => () => pointRequest.current?.abort(), [target.id, target.sha256, identity]);
  const queryPoint = useCallback((longitude: number, latitude: number) => {
    if (!info?.crs || !rendering) return;
    pointRequest.current?.abort();
    const controller = new AbortController(); pointRequest.current = controller;
    setPoint(null); setPointError(null);
    const params = target.source === 'project'
      ? new URLSearchParams({ path: target.projectPath ?? '', longitude: String(longitude), latitude: String(latitude) })
      : new URLSearchParams({ sha256: target.sha256, longitude: String(longitude), latitude: String(latitude) });
    const activeVar = selectedVariable ?? info?.temporal?.selected_variable;
    if (activeVar) {
      params.set('variable', activeVar);
      params.set('time_index', String(timeIndex));
    }
    void apiRequest<unknown>(`${base}/raster-point?${params}`, { signal: controller.signal }).then(parseRasterPoint).then((value) => {
      if (value.asset_id !== target.id || value.sha256 !== target.sha256 || value.longitude !== longitude || value.latitude !== latitude)
        throw new Error('查询结果与当前文件不匹配，请重试。');
      if (!controller.signal.aborted) setPoint(value);
    }).catch((error) => { if (!controller.signal.aborted) setPointError(error instanceof Error ? error.message : '像元查询失败。'); });
  }, [info?.crs, info?.temporal?.selected_variable, rendering, base, target.source, target.projectPath, target.id, target.sha256, selectedVariable, timeIndex]);
  const selectedBandInfo = info?.bands.find((item) => String(item.index) === band);
  const changeBand = (value: string) => { setBand(value); if (info && /^\d+$/.test(value)) setRange(defaultRange(info, Number(value))); };
  const isAmapRaster = basemap?.renderer === 'amap' && rasterLayers.length > 0;
  const renderSummary = mode === 'singleband' ? `波段 ${band}` : `RGB ${rgbBands}`;
  return <section className="min-w-0 space-y-2" aria-label="GeoTIFF地图预览">
    <div className="flex flex-wrap items-center justify-between gap-1.5 rounded-md border bg-muted/20 px-2.5 py-1.5 text-xs">
      <div className="flex flex-wrap items-center gap-1.5">
        {sessionId && (
          <BasemapDropdown
            sid={sessionId}
            selected={basemap ?? null}
            onSelect={setBasemap}
            preferred="none"
            allowClear
            align="left"
          />
        )}
        <Button
          type="button"
          size="sm"
          variant={renderPanelOpen ? 'secondary' : 'outline'}
          className="h-7 gap-1 px-2 text-xs font-normal"
          aria-expanded={renderPanelOpen}
          onClick={() => setRenderPanelOpen((prev) => !prev)}
        >
          <SlidersHorizontal className="size-3.5 text-muted-foreground" />
          <span>渲染参数</span>
          <span className="text-[11px] text-muted-foreground">({renderSummary})</span>
          <ChevronDown className={`size-3 text-muted-foreground transition-transform ${renderPanelOpen ? 'rotate-180' : ''}`} />
        </Button>
      </div>
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="h-7 gap-1 px-2 text-xs"
        disabled={!rendering}
        onClick={() => {
          pointRequest.current?.abort(); setPoint(null); setPointError(null);
          setTileReload(crypto.getRandomValues(new Uint32Array(4)).join('-'));
        }}
      >
        <RefreshCw className="size-3" />
        刷新图层
      </Button>
    </div>
    {renderPanelOpen && (
      <div className="space-y-2 rounded-xl border border-border/80 bg-card/85 p-3 text-xs">
        <div className="flex flex-wrap items-end gap-2.5">
          <div className="space-y-1">
            <span className="block text-muted-foreground">渲染方式</span>
            <Select value={mode} onValueChange={(value) => setMode(value as 'singleband' | 'rgb')}>
              <SelectTrigger aria-label="渲染方式" size="sm" className="h-8 min-w-24 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="singleband">单波段</SelectItem>
                <SelectItem value="rgb" disabled={(info?.bands.length ?? 0) < 3}>RGB</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {mode === 'singleband' ? <>
            <div className="space-y-1">
              <span className="block text-muted-foreground">波段</span>
              <Select value={String(band)} onValueChange={changeBand}>
                <SelectTrigger aria-label="波段" size="sm" className="h-8 max-w-52 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(info?.bands ?? []).map((item) => (
                    <SelectItem key={item.index} value={String(item.index)}>
                      波段 {item.index}{item.description ? ` (${item.description})` : ''} · {item.dtype} · {item.unit || '无单位'}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <label className="space-y-1"><span className="block text-muted-foreground">显示最小值</span><Input className="h-8 w-24 text-xs" type="number" step="any" value={range[0]} onChange={(event) => setRange(([_, high]) => [event.target.value, high])} /></label>
            <label className="space-y-1"><span className="block text-muted-foreground">显示最大值</span><Input className="h-8 w-24 text-xs" type="number" step="any" value={range[1]} onChange={(event) => setRange(([low]) => [low, event.target.value])} /></label>
            <div className="space-y-1">
              <span className="block text-muted-foreground">色带</span>
              <Select value={palette} onValueChange={setPalette}>
                <SelectTrigger aria-label="色带" size="sm" className="h-8 min-w-24 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {['viridis', 'RdYlGn', 'terrain', 'hot', 'gray'].map((item) => <SelectItem key={item} value={item}>{item}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
          </> : <label className="space-y-1"><span className="block text-muted-foreground">RGB波段</span><Input className="h-8 w-32 text-xs" value={rgbBands} onChange={(event) => setRgbBands(event.target.value)} aria-label="RGB波段，以逗号分隔" /></label>}
        </div>
        {mode === 'singleband' && <p className="text-[11px] text-muted-foreground">默认按 P2–P98 自动拉伸，可手动调整范围；点击地图查询像元值。</p>}
      </div>
    )}
    {info?.temporal && (
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border/80 bg-card/85 px-3 py-2 text-xs">
        <div className="flex items-center gap-1.5">
          <span className="text-muted-foreground">变量</span>
          <Select
            value={selectedVariable ?? info.temporal.selected_variable}
            onValueChange={(value) => {
              setSelectedVariable(value);
              setTimeIndex(0);
              setPoint(null);
            }}
          >
            <SelectTrigger aria-label="选择时空变量" size="sm" className="h-7 min-w-28 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(info.temporal.variables ?? []).map((v) => (
                <SelectItem key={v.name} value={v.name}>{v.label}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        {(info.temporal.time_count ?? 1) > 1 && (
          <div className="flex min-w-48 flex-1 flex-wrap items-center gap-1.5">
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 px-2 text-xs"
              aria-label="上一时间片"
              disabled={timeIndex <= 0}
              onClick={() => { setTimeIndex((i) => Math.max(0, i - 1)); setPoint(null); }}
            >
              ‹
            </Button>
            <input
              type="range"
              aria-label="时间片滑块"
              min={0}
              max={Math.max(0, (info.temporal.time_count ?? 1) - 1)}
              value={Math.min(timeIndex, Math.max(0, (info.temporal.time_count ?? 1) - 1))}
              onChange={(e) => { setTimeIndex(Number(e.target.value)); setPoint(null); }}
              className="h-1.5 min-w-24 flex-1 cursor-pointer accent-primary"
            />
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 px-2 text-xs"
              aria-label="下一时间片"
              disabled={timeIndex >= (info.temporal.time_count ?? 1) - 1}
              onClick={() => { setTimeIndex((i) => Math.min((info.temporal?.time_count ?? 1) - 1, i + 1)); setPoint(null); }}
            >
              ›
            </Button>
            <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
              {info.temporal.selected_time_label || `#${timeIndex + 1}`} ({timeIndex + 1}/{info.temporal.time_count})
            </span>
          </div>
        )}
      </div>
    )}
    {isAmapRaster && (
      <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/30 px-3 py-1.5 text-xs text-muted-foreground">
        <span>当前使用高德底图，影像已自动对齐显示（原数据保持 WGS84）。</span>
        <Button size="sm" variant="outline" className="h-6 px-2 text-xs" onClick={() => setBasemap(null)}>关闭底图</Button>
      </div>
    )}
    {mode === 'singleband' && selectedBandInfo?.valid_pixels === 0 && <p role="status" className="text-xs text-amber-700">当前波段无有效像元（全为 NoData），请切换其他波段。</p>}
    {info && !info.crs && <p role="status" className="text-xs text-amber-700">缺少坐标系（CRS），无法显示瓦片。</p>}
    {info && !initialBounds && <p role="status" className="text-xs text-muted-foreground">无法获取地理范围，请手动缩放浏览。</p>}
    {info?.crs && <MapViewer readOnly geoJson={EMPTY_FEATURE_COLLECTION} sessionId={sessionId ?? undefined} basemap={basemap ?? null}
      initialState={initialState} onStateChange={onStateChange} initialBounds={initialBounds} fitData={false} showScale showProperties={false}
      className={mapClassName ?? 'h-[380px] min-h-[280px] w-full rounded-lg border bg-muted'}
      rasterLayers={rasterLayers} onRasterClick={queryPoint} />}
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
    <RasterInfoPanel
      source={{
        kind: target.source,
        assetId: target.id,
        sha256: target.sha256,
        projectPath: target.projectPath,
        variable: selectedVariable,
        timeIndex,
      }}
      onInfo={receiveInfo}
    />
  </section>;
}
