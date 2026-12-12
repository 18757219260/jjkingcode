import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, Layers, X } from 'lucide-react';
import type { FeatureCollection, Geometry } from 'geojson';
import type { LatLngBoundsExpression } from 'leaflet';
import type { VectorPointInfo, VectorTileInfo } from '@/generated/protocol';
import type { MapPreviewState } from '@/types/preview';
import { apiRequest } from '@/lib/api';
import { parseVectorPoint } from '@/lib/previews';
import {
  buildVectorTileUrl,
  extractIdentifiedFeatureName,
  nonInternalFeatureProperties,
} from '@/lib/vectorStyling';
import { useChatStore } from '@/store/useChatStore';
import { MapViewer } from '@/components/viewers/MapViewer';
import { BasemapDropdown } from '@/components/workbench/BasemapDropdown';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { ErrorNotice, display } from '@/components/Feedback';

const EMPTY_FEATURE_COLLECTION: FeatureCollection = { type: 'FeatureCollection', features: [] };
const PREVIEW_TILE_COLOR = '#2563eb';
const highlightStyle = () => ({ color: '#f59e0b', fillColor: '#f59e0b', weight: 3, fillOpacity: 0.22 });

export interface VectorTileAssetViewerProps {
  info: VectorTileInfo;
  initialState?: MapPreviewState;
  onStateChange?: (state: MapPreviewState) => void;
  mapClassName?: string;
  onSelectLayer?: (layerName: string) => void;
}

export function VectorTileAssetViewer({
  info,
  initialState,
  onStateChange,
  mapClassName,
  onSelectLayer,
}: VectorTileAssetViewerProps) {
  const sessionId = useChatStore((state) => state.activeSessionId);
  const identity = useChatStore((state) => state.identityVersion);
  const [basemap, setBasemap] = useState<Parameters<typeof MapViewer>[0]['basemap']>(null);
  const [point, setPoint] = useState<VectorPointInfo | null>(null);
  const [pointError, setPointError] = useState<string | null>(null);
  const [propsOpen, setPropsOpen] = useState(false);
  const zoomRef = useRef<number>(typeof initialState?.zoom === 'number' ? initialState.zoom : 14);
  const pointRequest = useRef<AbortController | null>(null);

  useEffect(() => {
    setBasemap(null);
    setPoint(null);
    setPointError(null);
    setPropsOpen(false);
    pointRequest.current?.abort();
  }, [info.tile_id, identity]);

  useEffect(() => () => pointRequest.current?.abort(), [info.tile_id, identity]);

  const handleStateChange = useCallback(
    (state: MapPreviewState) => {
      if (typeof state.zoom === 'number' && Number.isFinite(state.zoom)) {
        zoomRef.current = state.zoom;
      }
      onStateChange?.(state);
    },
    [onStateChange],
  );

  const bounds = info.bounds_wgs84;
  const initialBounds: LatLngBoundsExpression | undefined =
    bounds.length === 4 &&
    bounds[0] >= -180 &&
    bounds[2] <= 180 &&
    bounds[1] >= -90 &&
    bounds[3] <= 90 &&
    bounds[0] < bounds[2] &&
    bounds[1] < bounds[3]
      ? [[bounds[1], bounds[0]], [bounds[3], bounds[2]]]
      : undefined;

  const validBoundsTuple: [number, number, number, number] | null =
    bounds.length === 4 && bounds[0] < bounds[2] && bounds[1] < bounds[3]
      ? [bounds[0], bounds[1], bounds[2], bounds[3]]
      : null;

  const rasterLayers = useMemo(
    () => [
      {
        id: `vector-tile-${info.tile_id}`,
        url: buildVectorTileUrl(info.tile_url, { color: PREVIEW_TILE_COLOR }),
        opacity: 1,
        zIndex: 350,
        bounds: validBoundsTuple,
      },
    ],
    [info.tile_id, info.tile_url, validBoundsTuple],
  );

  const highlightGeoJson = useMemo<FeatureCollection>(() => {
    if (!point?.found || !point.geometry) return EMPTY_FEATURE_COLLECTION;
    return {
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          id: point.fid ?? 'identified',
          properties: point.properties ?? {},
          geometry: point.geometry as unknown as Geometry,
        },
      ],
    };
  }, [point]);

  const queryPoint = useCallback(
    (longitude: number, latitude: number) => {
      pointRequest.current?.abort();
      const controller = new AbortController();
      pointRequest.current = controller;
      setPointError(null);
      const zoom = Math.max(0, Math.min(20, Math.round(zoomRef.current || 14)));
      const qs = new URLSearchParams({
        longitude: String(longitude),
        latitude: String(latitude),
        zoom: String(zoom),
      });
      const sep = info.point_url.includes('?') ? '&' : '?';
      void apiRequest<unknown>(`${info.point_url}${sep}${qs}`, { signal: controller.signal })
        .then(parseVectorPoint)
        .then((value) => {
          if (controller.signal.aborted) return;
          setPoint(value.found ? value : null);
          if (!value.found) setPropsOpen(false);
        })
        .catch((error) => {
          if (!controller.signal.aborted) {
            setPointError(error instanceof Error ? error.message : '要素查询失败。');
          }
        });
    },
    [info.point_url],
  );

  const featureName = point?.found
    ? (point.label || extractIdentifiedFeatureName(point.properties, point.fid))
    : '';
  const propEntries = useMemo(
    () => (point?.found ? nonInternalFeatureProperties(point.properties) : []),
    [point],
  );
  const isAmapOverlay = basemap?.renderer === 'amap';
  const layers = info.layers ?? [];

  return (
    <section className="min-w-0 space-y-2" aria-label="大规模矢量瓦片预览">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/20 px-2.5 py-1.5 text-xs">
        <div className="flex flex-wrap items-center gap-2">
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
          <span className="flex items-center gap-1.5 text-muted-foreground">
            <Layers className="size-3.5 shrink-0" />
            <span>
              {info.format.toUpperCase()} · {info.source_crs ?? 'WGS84'} · {info.feature_count.toLocaleString()} 个要素 · 瓦片渲染
            </span>
          </span>
        </div>

        {layers.length > 1 && onSelectLayer && (
          <div className="flex items-center gap-1.5">
            <span className="text-muted-foreground">图层</span>
            <Select value={info.selected_layer ?? layers[0]} onValueChange={onSelectLayer}>
              <SelectTrigger aria-label="选择图层" size="sm" className="h-7 min-w-28 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {layers.map((layerName) => (
                  <SelectItem key={layerName} value={layerName}>
                    {layerName}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}
      </div>

      {isAmapOverlay && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/30 px-3 py-1.5 text-xs text-muted-foreground"
        >
          <span>当前使用高德底图，矢量瓦片已自动对齐显示（原数据保持 WGS84）。</span>
          <Button size="sm" variant="outline" className="h-6 px-2 text-xs" onClick={() => setBasemap(null)}>
            关闭底图
          </Button>
        </div>
      )}

      {!initialBounds && (
        <p role="status" className="text-xs text-muted-foreground">
          无法获取地理范围，请手动缩放浏览。
        </p>
      )}

      <MapViewer
        readOnly
        geoJson={highlightGeoJson}
        featureStyle={highlightStyle}
        sessionId={sessionId ?? undefined}
        basemap={basemap ?? null}
        initialState={initialState}
        onStateChange={handleStateChange}
        initialBounds={initialBounds}
        fitData={false}
        showScale
        showProperties={false}
        className={mapClassName ?? 'h-[380px] min-h-[280px] w-full rounded-lg border bg-muted'}
        rasterLayers={rasterLayers}
        onRasterClick={queryPoint}
      />

      <ErrorNotice message={pointError} />

      {point?.found && (
        <div className="space-y-2 rounded-md border bg-card p-2.5 text-xs" aria-label="矢量要素识别结果">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <span className="truncate font-semibold text-foreground" title={featureName}>
                {featureName}
              </span>
              {point.area_mu !== null && (
                <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[11px] tabular-nums text-muted-foreground">
                  约 {point.area_mu} 亩
                </span>
              )}
            </div>
            <div className="flex items-center gap-1">
              {propEntries.length > 0 && (
                <Button
                  type="button"
                  size="sm"
                  variant={propsOpen ? 'secondary' : 'outline'}
                  className="h-6 gap-1 px-2 text-[11px]"
                  aria-expanded={propsOpen}
                  onClick={() => setPropsOpen((prev) => !prev)}
                >
                  <span>属性</span>
                  <ChevronDown className={`size-3 transition-transform ${propsOpen ? 'rotate-180' : ''}`} />
                </Button>
              )}
              <Button
                type="button"
                size="icon"
                variant="ghost"
                className="h-6 w-6 text-muted-foreground hover:text-foreground"
                aria-label="关闭要素信息"
                onClick={() => {
                  setPoint(null);
                  setPropsOpen(false);
                }}
              >
                <X className="size-3.5" />
              </Button>
            </div>
          </div>

          {propsOpen && propEntries.length > 0 && (
            <div className="max-h-48 overflow-auto rounded border bg-muted/20">
              <table className="w-full text-left">
                <tbody>
                  {propEntries.map(([key, val]) => (
                    <tr key={key} className="border-t first:border-t-0">
                      <th className="w-1/3 bg-muted/30 px-2 py-1 font-medium text-muted-foreground">{key}</th>
                      <td className="break-all px-2 py-1 text-foreground">{display(val)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
