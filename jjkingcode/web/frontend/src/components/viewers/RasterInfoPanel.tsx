import { useEffect, useRef } from 'react';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { parseRasterInfo } from '@/lib/previews';
import type { RasterInfo } from '@/generated/protocol';
import { ErrorNotice, Loading } from '@/components/Feedback';

type Source = {
  kind: 'artifact' | 'data' | 'resource' | 'project';
  assetId: string;
  sha256: string;
  parentId?: string;
  projectPath?: string;
  variable?: string | null;
  timeIndex?: number;
};

function pathFor(source: Source) {
  const temporal = new URLSearchParams();
  if (source.variable) {
    temporal.set('variable', source.variable);
    temporal.set('time_index', String(source.timeIndex ?? 0));
  } else if (typeof source.timeIndex === 'number' && source.timeIndex > 0) {
    temporal.set('time_index', String(source.timeIndex));
  }
  const extra = temporal.toString();
  if (source.kind === 'project') {
    const base = `/api/projects/${encodeURIComponent(source.assetId)}/raster-info?path=${encodeURIComponent(source.projectPath ?? '')}`;
    return extra ? `${base}&${extra}` : base;
  }
  const query = extra ? `?sha256=${source.sha256}&${extra}` : `?sha256=${source.sha256}`;
  if (source.kind === 'resource') return `/api/artifacts/${encodeURIComponent(source.parentId!)}/resources/${encodeURIComponent(source.assetId)}/raster-info${query}`;
  const collection = source.kind === 'artifact' ? 'artifacts' : 'data-assets';
  return `/api/${collection}/${encodeURIComponent(source.assetId)}/raster-info${query}`;
}

export function RasterInfoPanel({ source, onInfo, onError }: { source: Source; onInfo?: (info: RasterInfo) => void; onError?: (error: string) => void }) {
  const query = useOwnedQuery(pathFor(source), { parse: parseRasterInfo });
  const info = query.data;
  const matches = info?.asset_id === source.assetId && info.sha256 === source.sha256;
  const onInfoRef = useRef(onInfo);
  onInfoRef.current = onInfo;
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  useEffect(() => { if (info && matches) onInfoRef.current?.(info); }, [info, matches]);
  useEffect(() => { if (query.error || (info && !matches)) onErrorRef.current?.(query.error ?? '栅格元数据不匹配'); }, [query.error, info, matches]);
  return <section className="space-y-3 rounded-lg border p-3" aria-label="GeoTIFF空间元数据">
    <h3 className="text-sm font-semibold">GeoTIFF元数据</h3>
    <ErrorNotice message={query.error ?? (info && !matches ? '栅格信息与当前文件不匹配，请重试。' : undefined)} onRetry={query.refresh} />
    {!info && query.loading && <Loading text="加载中…" />}
    {info && matches && <>
      <dl className="grid grid-cols-[minmax(5rem,1fr)_3fr] gap-2 text-xs">
        <dt className="text-muted-foreground">尺寸</dt><dd>{info.width} × {info.height} · {info.pixel_count.toLocaleString()} 像元</dd>
        <dt className="text-muted-foreground">格式</dt><dd>{info.driver}</dd>
        <dt className="text-muted-foreground">CRS</dt><dd className="break-all">{info.crs ?? '未定义'}</dd>
        <dt className="text-muted-foreground">原生范围</dt><dd className="break-all font-mono">{info.bounds.map((value) => Number(value.toPrecision(8))).join(', ')}</dd>
        <dt className="text-muted-foreground">仿射变换</dt><dd className="break-all font-mono">{info.transform.map((value) => Number(value.toPrecision(8))).join(', ')}</dd>
      </dl>
      <div className="overflow-x-auto"><table className="w-full text-left text-xs"><thead><tr><th>波段</th><th>类型</th><th>解释</th><th>单位</th><th>Scale / Offset</th><th>NoData</th></tr></thead>
        <tbody>{info.bands.map((band) => <tr key={band.index} className="border-t"><td>{band.index}</td><td>{band.dtype}</td><td>{band.color_interpretation}</td><td>{band.unit || '—'}</td>
          <td>{band.scale} / {band.offset}</td><td>{band.nodata_is_nan ? 'NaN' : band.nodata ?? '—'}</td></tr>)}</tbody></table></div>
      {!info.crs && <p role="status" className="text-xs text-amber-700">该影像缺少坐标系（CRS），无法定位显示。</p>}
    </>}
  </section>;
}
