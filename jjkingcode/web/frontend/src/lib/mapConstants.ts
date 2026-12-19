import type { Feature } from 'geojson';

export const MAX_MAP_ZOOM = 26;
export const AMAP_SATELLITE_DATA_ZOOMS: [number, number] = [3, 18];
export const DEFAULT_CHINA_VIEW = { lat: 35.0, lng: 105.0, zoom: 4 } as const;

export const SQM_PER_MU = 2000 / 3;
export const MAX_TILE_PNG_BYTES = 512 * 1024;
export const MAX_VECTOR_IMPORT_BYTES = 8 * 1024 * 1024;

export const RASTER_EXT_RE = /\.(tif|tiff|geotiff|dem|hgt|asc|jp2|vrt)$/i;
export const TEMPORAL_RASTER_EXT_RE = /\.(nc|h5|hdf)$/i;
export const VECTOR_PREVIEW_EXT_RE = /\.(geojson|shp|kml|gpx|gpkg|geoparquet|gdb)$/i;
export const VECTOR_UPLOAD_EXT_RE = /\.(geojson|json|kml|gpx|shp|gpkg|zip|geoparquet)$/i;
export const VECTOR_IMPORT_PICK_EXT_RE = /\.(geojson|json|kml|gpx|shp|shx|dbf|prj|cpg|gpkg|zip|geoparquet)$/i;
export const VECTOR_UPLOAD_ACCEPT = '.geojson,.json,.zip,.shp,.shx,.dbf,.prj,.cpg,.kml,.gpx,.gpkg,.geoparquet';

export function isAgriLayerId(id: string): boolean {
  return id.startsWith('agri_plot_') || id.startsWith('agri_geom_');
}

export function extractAgriPlotId(layer: { id: string; agriPlotId?: string }): string {
  return layer.agriPlotId ?? layer.id.replace(/^agri_plot_/, '');
}

export function extractFeatureParcelUid(feature?: Feature | null, layerId?: string): string | null {
  if (!feature) return null;
  if (layerId && !isAgriLayerId(layerId)) return null;
  const props = (feature.properties ?? {}) as Record<string, unknown>;
  if (typeof props.parcel_uid === 'string' && props.parcel_uid.trim()) {
    return props.parcel_uid.trim();
  }
  if (layerId && isAgriLayerId(layerId) && typeof feature.id === 'string' && feature.id.trim()) {
    return feature.id.trim();
  }
  return null;
}

export interface ParcelVisualStyle {
  color: string;
  fillColor: string;
  weight: number;
  fillOpacity: number;
  dashArray?: string;
  roleLabel: string;
  gradeLabel: string;
  isApproximate: boolean;
}

export function resolveAgriParcelStyle(feature?: Feature | null, fallbackColor = '#059669'): ParcelVisualStyle {
  const props = ((feature?.properties ?? {}) as Record<string, unknown>);
  const qaFlag = typeof props.qa_flag === 'string' ? props.qa_flag : 'ok';
  const role = typeof props.membership_role === 'string' ? props.membership_role : 'candidate';
  const grade = typeof props.coord_source_grade === 'string' ? props.coord_source_grade : 'survey_wgs84';
  const isApprox = props.approximate === true || grade.startsWith('gcj02_');
  const gradeLabel = isApprox ? 'GCJ-02 近似' : (grade === 'survey_wgs84' ? 'WGS-84 实测' : 'WGS-84 编辑');

  if (qaFlag === 'sliver_quarantined' || role === 'sliver_quarantined') {
    return {
      color: '#dc2626',
      fillColor: '#ef4444',
      weight: 2,
      fillOpacity: 0.28,
      dashArray: '4 4',
      roleLabel: '碎面隔离 (<10m²)',
      gradeLabel,
      isApproximate: isApprox,
    };
  }
  if (role === 'confirmed') {
    return {
      color: fallbackColor || '#059669',
      fillColor: fallbackColor || '#10b981',
      weight: 2.2,
      fillOpacity: 0.24,
      ...(isApprox ? { dashArray: '6 3' } : {}),
      roleLabel: '已确认实种',
      gradeLabel,
      isApproximate: isApprox,
    };
  }
  if (role === 'excluded') {
    return {
      color: '#64748b',
      fillColor: '#94a3b8',
      weight: 1.5,
      fillOpacity: 0.08,
      dashArray: '3 4',
      roleLabel: '已排除',
      gradeLabel,
      isApproximate: isApprox,
    };
  }
  return {
    color: '#0284c7',
    fillColor: '#38bdf8',
    weight: 1.8,
    fillOpacity: 0.16,
    ...(isApprox ? { dashArray: '5 3' } : {}),
    roleLabel: '候选池',
    gradeLabel,
    isApproximate: isApprox,
  };
}
