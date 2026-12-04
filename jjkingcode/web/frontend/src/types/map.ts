import type { Feature, FeatureCollection } from 'geojson';
import type { FileReference, GisProviderInfo, MapPacketInfo, MapPacketRequest, MapSnapshot, VectorImportResult } from '@/generated/protocol';
import type { MapPreviewState } from './preview';

export interface MapFocusRequest { revision: number; center: [number, number]; zoom: number }
export interface MapLayer {
  id: string; label: string; data: FeatureCollection; sourceRefs: FileReference[]; visible: boolean; coordinateApproximate?: boolean;
  agriPlotId?: string;
  agriGeometryId?: string;
  agriPlotName?: string;
  agriMeta?: { area_mu?: number | null; computed_area_mu?: number | null; centroid?: [number, number] | null };
  importInfo?: Pick<VectorImportResult, 'format' | 'source_crs' | 'crs_source' | 'transformed' | 'topology_checked' | 'warnings'>;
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
  bounds?: [number, number, number, number] | null; // [minLng, minLat, maxLng, maxLat] WGS84
  opacity: number;
  visible: boolean;
  zIndex: number;
  bands?: Array<{ band?: number; index?: number; dtype: string }>;
  mode?: 'singleband' | 'rgb';
}
export interface MapSelection { packet: MapPacketInfo; revision: number; geomType?: string; label?: string }
export interface MapLocation {
  source: 'device' | 'nominatim'; description: string; address?: string; accuracyM: number | null; latitude: number; longitude: number;
}
export interface MapDraft {
  location?: MapLocation | null;
  label: string;
  view: MapPreviewState;
  focus: MapFocusRequest | null;
  basemap: GisProviderInfo | null;
  layers: MapLayer[];
  rasterLayers: MapRasterLayer[];
  drawingVisible?: boolean;
  selected: string[];
  selection: MapSnapshot['origin']['selection'];
  reference: MapSelection | null;
  references?: MapSelection[];
  pendingPlotBind?: { plotId: string; plotName: string } | null;
  pending: MapPacketRequest | null;
  creating: boolean;
  error: string | null;
}
