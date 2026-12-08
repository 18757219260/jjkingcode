import type { Geometry, Position } from 'geojson';
import type { RasterZonalResult } from '@/generated/protocol';

function collectPolygons(geom: Geometry | null | undefined, out: Position[][][]): void {
  if (!geom) return;
  if (geom.type === 'Polygon') {
    if (geom.coordinates.length > 0) {
      out.push(geom.coordinates);
    }
    return;
  }
  if (geom.type === 'MultiPolygon') {
    for (const poly of geom.coordinates) {
      if (poly.length > 0) {
        out.push(poly);
      }
    }
    return;
  }
  if (geom.type === 'GeometryCollection') {
    for (const child of geom.geometries) {
      collectPolygons(child, out);
    }
  }
}

export function extractSelectedPolygonGeometry(
  geometries: Array<Geometry | null | undefined>,
): Geometry | null {
  const polygons: Position[][][] = [];
  for (const geom of geometries) {
    collectPolygons(geom, polygons);
  }
  if (polygons.length === 0) return null;
  if (polygons.length === 1) {
    return { type: 'Polygon', coordinates: polygons[0] };
  }
  return { type: 'MultiPolygon', coordinates: polygons };
}

function fmtStat(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return String(Number(value.toPrecision(5)));
}

export function formatZonalStatsMarkdown(params: {
  regionLabel: string;
  areaMu?: number | null;
  results: Array<{ layerLabel: string; result: RasterZonalResult }>;
}): string {
  const areaText =
    typeof params.areaMu === 'number' && Number.isFinite(params.areaMu)
      ? `（约 ${params.areaMu} 亩）`
      : '';
  const lines: string[] = [`### 区域遥感统计：${params.regionLabel}${areaText}`];

  for (const { layerLabel, result } of params.results) {
    const sliceParts: string[] = [];
    if (result.variable) sliceParts.push(`变量 \`${result.variable}\``);
    if (result.time_label) sliceParts.push(`时间 ${result.time_label}`);
    const sliceText = sliceParts.length > 0 ? ` [${sliceParts.join(' · ')}]` : '';

    if (!result.intersects) {
      lines.push(`- **${layerLabel}**${sliceText}：所选多边形与影像范围未重叠。`);
      continue;
    }

    const flags: string[] = [];
    if (result.sampled) flags.push('网格降采样统计');
    if (result.all_touched_used) flags.push('亚像元 all_touched');
    const flagText = flags.length > 0 ? ` _(${flags.join('，')})_` : '';
    lines.push(`- **${layerLabel}**${sliceText}${flagText}`);
    lines.push('  | 波段 | 有效像元 | 最小值 | 均值 | 最大值 | 标准差 | 中位数(P50) | 单位 |');
    lines.push('  | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |');

    for (const band of result.bands ?? []) {
      const bandLabel = band.description ? `B${band.band} (${band.description})` : `B${band.band}`;
      const validRatioPct = `${Math.round((band.valid_ratio ?? 0) * 100)}%`;
      const validText = `${band.valid_pixels}/${band.total_pixels} (${validRatioPct})`;
      lines.push(
        `  | ${bandLabel} | ${validText} | ${fmtStat(band.min)} | ${fmtStat(band.mean)} | ${fmtStat(band.max)} | ${fmtStat(band.std)} | ${fmtStat(band.p50)} | ${band.unit || '—'} |`,
      );
    }
  }

  return lines.join('\n');
}
