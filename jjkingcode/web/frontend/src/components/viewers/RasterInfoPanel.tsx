import { useEffect, useRef } from 'react';
import { useOwnedQuery } from '@/lib/useOwnedQuery';
import { parseRasterInfo } from '@/lib/previews';
import type { RasterInfo } from '@/generated/protocol';
import { ErrorNotice, Loading } from '@/components/Feedback';

type Source = { kind: 'artifact' | 'data' | 'resource'; assetId: string; sha256: string; parentId?: string };

function pathFor(source: Source) {
  const query = `?sha256=${source.sha256}`;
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
    <ErrorNotice message={query.error ?? (info && !matches ? '栅格元数据身份或版本不匹配，已拒绝显示。' : undefined)} onRetry={query.refresh} />
    {!info && query.loading && <Loading text="在受限读取进程中核验栅格元数据…" />}
    {info && matches && <>
      <dl className="grid grid-cols-[minmax(5rem,1fr)_3fr] gap-2 text-xs">
        <dt className="text-muted-foreground">尺寸</dt><dd>{info.width} × {info.height} · {info.pixel_count.toLocaleString()} 像元</dd>
        <dt className="text-muted-foreground">格式</dt><dd>{info.driver}</dd>
        <dt className="text-muted-foreground">CRS</dt><dd className="break-all">{info.crs ?? '未定义；不猜测坐标系'}</dd>
        <dt className="text-muted-foreground">原生范围</dt><dd className="break-all font-mono">{info.bounds.map((value) => Number(value.toPrecision(8))).join(', ')}</dd>
        <dt className="text-muted-foreground">仿射变换</dt><dd className="break-all font-mono">{info.transform.map((value) => Number(value.toPrecision(8))).join(', ')}</dd>
      </dl>
      <div className="overflow-x-auto"><table className="w-full text-left text-xs"><thead><tr><th>波段</th><th>类型</th><th>解释</th><th>单位</th><th>Scale / Offset</th><th>NoData</th></tr></thead>
        <tbody>{info.bands.map((band) => <tr key={band.index} className="border-t"><td>{band.index}</td><td>{band.dtype}</td><td>{band.color_interpretation}</td><td>{band.unit || '—'}</td>
          <td>{band.scale} / {band.offset}</td><td>{band.nodata_is_nan ? 'NaN' : band.nodata ?? '—'}</td></tr>)}</tbody></table></div>
      {!info.crs && <p role="status" className="text-xs text-amber-700">该数据没有CRS；地图服务不会猜坐标系或自动定位。</p>}
      <p className="break-all font-mono text-[10px] text-muted-foreground">SHA-256 {info.sha256}</p>
      <p role="status" className="text-xs text-muted-foreground">此处展示已校验文件的真实元数据；需要在声明式地图中配置范围与色带以显示瓦片并查询像元。</p>
    </>}
  </section>;
}
