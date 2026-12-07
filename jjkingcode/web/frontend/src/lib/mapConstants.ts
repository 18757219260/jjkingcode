export const MAX_MAP_ZOOM = 26;
export const AMAP_SATELLITE_DATA_ZOOMS: [number, number] = [3, 18];
export const DEFAULT_CHINA_VIEW = { lat: 35.0, lng: 105.0, zoom: 4 } as const;

export const SQM_PER_MU = 2000 / 3;
export const MAX_TILE_PNG_BYTES = 512 * 1024;
export const MAX_VECTOR_IMPORT_BYTES = 8 * 1024 * 1024;

export const RASTER_EXT_RE = /\.(tif|tiff|geotiff|dem)$/i;
export const VECTOR_PREVIEW_EXT_RE = /\.(geojson|shp|kml|gpx|gpkg)$/i;
export const VECTOR_UPLOAD_EXT_RE = /\.(geojson|json|kml|gpx|shp|gpkg|zip)$/i;
export const VECTOR_IMPORT_PICK_EXT_RE = /\.(geojson|json|kml|gpx|shp|shx|dbf|prj|cpg|gpkg|zip)$/i;
export const VECTOR_UPLOAD_ACCEPT = '.geojson,.json,.zip,.shp,.shx,.dbf,.prj,.cpg,.kml,.gpx,.gpkg';

export function isAgriLayerId(id: string): boolean {
  return id.startsWith('agri_plot_') || id.startsWith('agri_geom_');
}

export function extractAgriPlotId(layer: { id: string; agriPlotId?: string }): string {
  return layer.agriPlotId ?? layer.id.replace(/^agri_plot_/, '');
}
