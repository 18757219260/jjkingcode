import type { Feature, FeatureCollection, Geometry, Position } from 'geojson';
import { computeGeometryAreaMu } from './mapCoordinates';

const INTERNAL_KEYS = new Set(['__mapKey', '__layerId', '__tileHighlight']);
const FORBIDDEN_FARM_BROADCAST_KEYS = new Set(['ledger_area_mu', 'plot_area_mu', 'default_ledger_area_mu']);

export function sanitizeExportFilename(
  stem: string,
  ext: 'geojson' | 'kml',
  fallback = '地图地块',
): string {
  let clean = (stem || '').trim();
  clean = clean.replace(/\.(?:geo)?json$/i, '').replace(/\.kml$/i, '').trim();
  clean = clean.replace(/[\\/:*?"<>|\x00-\x1f]+/g, '_').replace(/\s+/g, ' ').replace(/^[._\s]+|[._\s]+$/g, '');
  if (!clean) clean = fallback;
  const clipped = clean.slice(0, 60).replace(/[._\s]+$/g, '') || fallback;
  return `${clipped}.${ext}`;
}

export function buildCleanFeatureCollection(features: Feature[]): FeatureCollection {
  const cleaned: Feature[] = features.map((feat, idx) => {
    const rawProps = feat.properties && typeof feat.properties === 'object' ? feat.properties : {};
    const props: Record<string, unknown> = {};
    const isAgriParcel = typeof (rawProps as Record<string, unknown>).parcel_uid === 'string'
      || (rawProps as Record<string, unknown>).origin === 'agri_plot';
    for (const [k, v] of Object.entries(rawProps)) {
      if (INTERNAL_KEYS.has(k) || FORBIDDEN_FARM_BROADCAST_KEYS.has(k) || k.toLowerCase().startsWith('ro_')) {
        continue;
      }
      if (isAgriParcel && k === 'area_mu' && typeof (rawProps as Record<string, unknown>).geom_area_mu === 'number') {
        // Never export broadcasted farm-level area_mu onto an individual parcel!
        continue;
      }
      props[k] = v;
    }
    if (!props.name && !props['名称']) {
      props.name = `要素_${idx + 1}`;
    }
    if (!isAgriParcel && (props.area_mu === undefined || props.area_mu === null)) {
      const est = computeGeometryAreaMu(feat.geometry);
      if (est !== null) {
        props.area_mu = est;
      }
    } else if (isAgriParcel && (props.geom_area_mu === undefined || props.geom_area_mu === null)) {
      const est = computeGeometryAreaMu(feat.geometry);
      if (est !== null) {
        props.geom_area_mu = est;
      }
    }
    return {
      type: 'Feature',
      ...(feat.id !== undefined ? { id: feat.id } : {}),
      properties: props,
      geometry: feat.geometry,
    };
  });
  return {
    type: 'FeatureCollection',
    features: cleaned,
  };
}

export function serializeGeoJson(fc: FeatureCollection): string {
  return JSON.stringify(fc, null, 2);
}

function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function formatKmlCoords(points: Position[]): string {
  return points
    .filter((pt) => Array.isArray(pt) && pt.length >= 2 && Number.isFinite(pt[0]) && Number.isFinite(pt[1]))
    .map((pt) => (pt.length >= 3 && Number.isFinite(pt[2]) ? `${pt[0]},${pt[1]},${pt[2]}` : `${pt[0]},${pt[1]},0`))
    .join(' ');
}

function kmlPolygonXml(rings: Position[][]): string {
  if (!rings.length) return '';
  const outer = `<outerBoundaryIs><LinearRing><coordinates>${formatKmlCoords(rings[0])}</coordinates></LinearRing></outerBoundaryIs>`;
  const inners = rings
    .slice(1)
    .map((r) => `<innerBoundaryIs><LinearRing><coordinates>${formatKmlCoords(r)}</coordinates></LinearRing></innerBoundaryIs>`)
    .join('');
  return `<Polygon>${outer}${inners}</Polygon>`;
}

function kmlGeometryXml(geometry: Geometry | null): string {
  if (!geometry) return '';
  switch (geometry.type) {
    case 'Point':
      return `<Point><coordinates>${formatKmlCoords([geometry.coordinates])}</coordinates></Point>`;
    case 'MultiPoint':
      return `<MultiGeometry>${geometry.coordinates.map((pt) => `<Point><coordinates>${formatKmlCoords([pt])}</coordinates></Point>`).join('')}</MultiGeometry>`;
    case 'LineString':
      return `<LineString><coordinates>${formatKmlCoords(geometry.coordinates)}</coordinates></LineString>`;
    case 'MultiLineString':
      return `<MultiGeometry>${geometry.coordinates.map((line) => `<LineString><coordinates>${formatKmlCoords(line)}</coordinates></LineString>`).join('')}</MultiGeometry>`;
    case 'Polygon':
      return kmlPolygonXml(geometry.coordinates);
    case 'MultiPolygon':
      return `<MultiGeometry>${geometry.coordinates.map((poly) => kmlPolygonXml(poly)).join('')}</MultiGeometry>`;
    case 'GeometryCollection':
      return `<MultiGeometry>${geometry.geometries.map((g) => kmlGeometryXml(g)).join('')}</MultiGeometry>`;
    default:
      return '';
  }
}

export function serializeKml(fc: FeatureCollection, documentName = '地图地块导出'): string {
  const placemarks = fc.features.map((feat, idx) => {
    const props = feat.properties && typeof feat.properties === 'object' ? feat.properties : {};
    const nameRaw = props.name ?? props['名称'] ?? props.plot_name ?? props.label ?? `要素 ${idx + 1}`;
    const name = escapeXml(String(nameRaw));
    const descEntries = Object.entries(props)
      .filter(([k, v]) => k !== 'name' && v !== undefined && v !== null && v !== '')
      .map(([k, v]) => `${escapeXml(k)}: ${escapeXml(String(v))}`);
    const descXml = descEntries.length ? `<description>${descEntries.join('\n')}</description>` : '';
    const geomXml = kmlGeometryXml(feat.geometry);
    return `<Placemark><name>${name}</name>${descXml}${geomXml}</Placemark>`;
  });
  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<kml xmlns="http://www.opengis.net/kml/2.2">',
    `<Document><name>${escapeXml(documentName)}</name>`,
    ...placemarks,
    '</Document>',
    '</kml>',
  ].join('\n');
}

export function triggerBlobDownload(content: string, filename: string, mimeType: string): void {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  try {
    link.click();
  } finally {
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

export function downloadFeaturesAsGeoJson(features: Feature[], stem: string): string {
  const fc = buildCleanFeatureCollection(features);
  const filename = sanitizeExportFilename(stem, 'geojson');
  triggerBlobDownload(serializeGeoJson(fc), filename, 'application/geo+json;charset=utf-8');
  return filename;
}

export function downloadFeaturesAsKml(features: Feature[], stem: string): string {
  const fc = buildCleanFeatureCollection(features);
  const filename = sanitizeExportFilename(stem, 'kml');
  triggerBlobDownload(serializeKml(fc, stem || '地图地块导出'), filename, 'application/vnd.google-earth.kml+xml;charset=utf-8');
  return filename;
}
