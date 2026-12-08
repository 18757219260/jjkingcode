import type { VectorTileInfo } from '@/generated/protocol';

export interface Project {
  id: string;
  name: string;
  root_path: string;
  created_at: number;
  last_opened_at: number;
  session_count: number;
  active_run_count: number;
}

export interface DirectoryEntry {
  name: string;
  path: string;
}

export interface DirectoryBrowseResult {
  path: string;
  parent: string | null;
  entries: DirectoryEntry[];
}

export interface ProjectFileEntry {
  name: string;
  path: string;
  kind: 'directory' | 'file';
  size_bytes: number | null;
  content_type: string;
  editable: boolean;
  modified_at: number;
}

export interface ProjectFileListing {
  project_id: string;
  project_name: string;
  root_path: string;
  path: string;
  entries: ProjectFileEntry[];
  truncated: boolean;
}

export interface ProjectFileDocument {
  path: string;
  name: string;
  kind: 'text' | 'image' | 'audio' | 'raster' | 'geojson' | 'vector_tiles' | 'table' | 'document' | 'workbook' | 'download' | 'html' | 'json';
  content_type: string;
  size_bytes: number;
  sha256: string | null;
  raster_capable?: boolean;
  editable: boolean;
  text: string | null;
  truncated: boolean;
  reason?: string;
  data?: Record<string, unknown>;
  vector_tile?: VectorTileInfo;
  vector_meta?: {
    format?: string;
    source_crs?: string;
    feature_count?: number;
    warnings?: string[];
    layers?: string[];
    selected_layer?: string;
  };
  columns?: string[];
  rows?: unknown[][];
  total_rows?: number;
  pages?: Array<{ page: number; text: string }>;
  page?: number;
  page_count?: number;
  status?: string;
  renderable?: boolean;
  sheets?: string[];
  sheet?: string;
}
