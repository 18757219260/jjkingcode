import type { JsonValue, RunStatusData, PublishedArtifact } from '@/generated/protocol';

export type WorkbenchTab = 'files' | 'runs' | 'map' | 'agri' | 'skills';
export type FilesSection = 'project' | 'output' | 'input';
export type RunsViewMode = 'list' | 'timeline';
export type MobileView = 'sessions' | 'chat' | 'workbench';
export interface SkillItem {
  name: string; description: string; source: string; context: string;
  tools: string[]; argument_hint: string; user_invocable: boolean;
  available: boolean; unavailable_tools: string[]; readiness: string;
}
export interface RunItem {
  id: string; session_id: string; skill_name: string | null; title: string;
  status: RunStatusData['state']; sequence: number; kind: 'agent' | 'command';
  parent_run_id: string | null; request_key: string | null;
  termination_confirmed: boolean | null; exit_code: number | null;
  created_at: number; updated_at: number; finished_at: number | null;
  retryable: boolean; editable: boolean;
}
export interface RunEvent {
  type: string; data: Record<string, JsonValue>; sequence: number; ts: number;
}
export interface RunDetail extends RunItem {
  events: RunEvent[]; events_truncated: boolean; artifacts: ArtifactItem[];
  execution?: { path: string; runtime: string; timeout: number };
  input_manifest?: Array<{ path: string; kind: string; size_bytes: number; sha256: string }>;
}
export interface WorkspaceFile {
  name: string; path: string; kind: 'file' | 'directory' | 'unavailable';
  size_bytes: number | null; readable: boolean;
}
export interface FileListing {
  path: string; entries: WorkspaceFile[]; truncated: boolean; editable: boolean;
}
export interface FileDocument {
  path: string; text: string | null; sha256: string; size_bytes: number;
  editable: boolean; reason: string;
}
export type ArtifactItem = PublishedArtifact;
export interface ChartSpec {
  type: 'chart'; chart_type: 'line' | 'bar' | 'scatter'; title?: string;
  x_label?: string; y_label?: string; x: Array<string | number>;
  series: Array<{ name: string; values: Array<number | null> }>;
}
export interface Capabilities {
  skills_count: number; profile: string; profiles: string[]; permission_modes: string[];
  automatic_skill_routing: boolean; agri_records: boolean;
  workspace: { text_edit_max_bytes: number; snapshot_max_bytes: number; snapshot_max_files: number;
    log_max_bytes: number; log_page_bytes: number; script_execution: boolean;
    runtimes: Array<{ name: 'python' | 'node' | 'shell'; available: boolean; extensions: string[] }> };
  execution: { trusted_users_only: boolean; os_sandbox: boolean; mode: 'trusted' | 'bwrap' | 'invalid';
    bwrap_configured: boolean; message: string };
}
