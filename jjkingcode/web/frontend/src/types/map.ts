import type { Feature, FeatureCollection, Geometry } from 'geojson';
import type {
  FileReference,
  GisProviderInfo,
  MapPacketInfo,
  MapPacketRequest,
  MapSnapshot,
  RasterBandInfo,
  RasterPointInfo,
  RasterTemporalMeta,
  VectorFieldInfo,
  VectorImportResult,
} from '@/generated/protocol';
import type { RasterPalette, RgbStretchMode } from '@/lib/vectorStyling';
import type { MapPreviewState } from './preview';

export interface MapFocusRequest { revision: number; center: [number, number]; zoom: number }
export interface MapLayer {
  id: string; label: string; data: FeatureCollection; sourceRefs: FileReference[]; visible: boolean; coordinateApproximate?: boolean;
  color?: string;
  styleField?: string | null;
  agriPlotId?: string;
  agriGeometryId?: string;
  agriPlotName?: string;
  agriMeta?: {
    area_mu?: number | null;
    computed_area_mu?: number | null;
    parcel_count?: number;
    sliver_count?: number;
    centroid?: [number, number] | null;
  };
  importInfo?: Pick<VectorImportResult, 'format' | 'source_crs' | 'crs_source' | 'transformed' | 'topology_checked' | 'warnings'>;
}
export interface MapVectorTileLayer {
  id: string;
  tileId: string;
  label: string;
  tileUrl: string;
  pointUrl: string;
  bounds: [number, number, number, number] | null;
  featureCount: number;
  vertexCount: number;
  sourceCrs?: string | null;
  format: string;
  fields: VectorFieldInfo[];
  color?: string;
  styleField: string | null;
  opacity: number;
  visible: boolean;
  zIndex: number;
  outlineMinZoom: number;
  labelField?: string | null;
  defaultLabelField?: string | null;
  labelMinZoom?: number;
  filterField?: string | null;
  filterValue?: string | null;
  sourceRefs?: FileReference[];
}
export interface IdentifiedTileFeature {
  layerId: string;
  tileId: string;
  layerLabel: string;
  fid: number;
  label: string;
  areaMu: number | null;
  geometry: Geometry | null;
  properties: Record<string, unknown>;
  longitude: number;
  latitude: number;
}
export interface RemovedMapFeature {
  layerId: string; layerLabel: string; feature: Feature; index: number;
  layerMetadata?: Omit<MapLayer, 'data'>;
}
export interface MapRasterLayer {
  id: string;
  label: string;
  source: 'artifact' | 'data';
  assetId: string;
  sha256: string;
  url: string;
  tileUrlBase?: string;
  pointUrl?: string;
  zonalUrl?: string;
  infoUrlBase?: string;
  overviewStatusUrl?: string | null;
  bounds?: [number, number, number, number] | null; // [minLng, minLat, maxLng, maxLat] WGS84
  opacity: number;
  visible: boolean;
  zIndex: number;
  bands?: Array<{ band?: number; index?: number; dtype: string }>;
  bandDetails?: RasterBandInfo[];
  mode?: 'singleband' | 'rgb';
  band?: number;
  vmin?: number;
  vmax?: number;
  palette?: RasterPalette;
  rgbBands?: [number, number, number];
  rgbStretch?: RgbStretchMode;
  rgbClip?: string;
  rgbVmin?: number;
  rgbVmax?: number;
  temporal?: RasterTemporalMeta | null;
  variable?: string | null;
  timeIndex?: number;
}
export interface IdentifiedRasterPoint {
  layerId: string;
  layerLabel: string;
  longitude: number;
  latitude: number;
  crs: string | null;
  column: number | null;
  row: number | null;
  bands: RasterPointInfo['bands'];
}
export interface MapSelection { packet: MapPacketInfo; revision: number; geomType?: string; label?: string }
export interface MapLocation {
  source: 'device' | 'nominatim'; description: string; address?: string; accuracyM: number | null; latitude: number; longitude: number;
}
export interface MapCanvasState {
  location?: MapLocation | null;
  label: string;
  view: MapPreviewState;
  focus: MapFocusRequest | null;
  basemap: GisProviderInfo | null;
  preferredBasemap?: string | null;
  layers: MapLayer[];
  rasterLayers: MapRasterLayer[];
  vectorTileLayers?: MapVectorTileLayer[];
  identifiedTileFeature?: IdentifiedTileFeature | null;
  identifiedRasterPoint?: IdentifiedRasterPoint | null;
  drawingVisible?: boolean;
  selected: string[];
  selection: MapSnapshot['origin']['selection'];
  pendingPlotBind?: { plotId: string; plotName: string } | null;
  error: string | null;
}

export interface MapSessionQuote {
  reference: MapSelection | null;
  references?: MapSelection[];
  pending: MapPacketRequest | null;
  creating: boolean;
}

export type MapDraft = MapCanvasState & MapSessionQuote;
