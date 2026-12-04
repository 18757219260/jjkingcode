export interface RollbackFileChange {
  path: string;
  action: 'delete' | 'restore' | 'revert';
  status: 'ready' | 'conflict' | 'unrecoverable';
  conflict_reason: string | null;
  is_text: boolean;
  added_lines: number | null;
  removed_lines: number | null;
  before_exists: boolean;
  after_exists: boolean;
}

export interface RollbackAgriCommit {
  record_id: string;
  table_name: string;
  plot_id: string | null;
  season_id: string | null;
  plot_name: string | null;
  season_label: string | null;
  crop_type: string | null;
  save_mode: 'assigned' | 'unassigned';
  action_summary: string;
  created_at: string | null;
  status: 'ready' | 'conflict' | 'already_reverted';
  conflict_reason: string | null;
}

export interface RollbackArtifact {
  id: string;
  run_id: string;
  filename: string;
  kind: string;
  size_bytes: number;
}

export interface RollbackDraftChange {
  changed: boolean;
  before_exists: boolean;
  after_exists: boolean;
  summary: string;
}

export interface RollbackOtherSession {
  session_id: string;
  title: string;
  run_id: string | null;
}

export interface RollbackPreview {
  session_id: string;
  target_message_id: number;
  restored_prompt: string;
  removed_messages: number;
  removed_turns: number;
  has_file_checkpoint: boolean;
  scan_truncated: boolean;
  files: RollbackFileChange[];
  agri_commits: RollbackAgriCommit[];
  draft_change: RollbackDraftChange;
  artifacts: RollbackArtifact[];
  other_active_sessions: RollbackOtherSession[];
}

export interface RollbackOptions {
  revert_files: boolean;
  revert_agri: boolean;
  force_file_conflicts?: boolean;
}

export interface RollbackResult {
  ok: boolean;
  session_id: string;
  target_message_id: number;
  restored_prompt: string;
  removed_messages: number;
  reverted_files: string[];
  skipped_files: Array<{ path: string; reason: string }>;
  reverted_agri: RollbackAgriCommit[];
  skipped_agri: RollbackAgriCommit[];
  draft_restored: boolean;
  removed_artifacts: number;
}

export function parsePersistedMessageId(id: string): number | null {
  const match = /^msg:(\d+)$/.exec(id);
  if (!match) return null;
  const num = Number(match[1]);
  return Number.isSafeInteger(num) && num >= 1 ? num : null;
}
