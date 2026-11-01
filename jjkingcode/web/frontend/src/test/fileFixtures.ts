import type { BrowserDocument, BrowserEntry, BrowserListing } from '@/generated/protocol';
import type { RunDetail } from '@/types/workbench';

export const browserEntry: BrowserEntry = { name: 'source.csv', path: 'a'.repeat(32), kind: 'file', size_bytes: 30,
  source: 'upload', content_type: 'text/csv', reference: { kind: 'data', id: 'a'.repeat(32), sha256: 'b'.repeat(64) },
  run_id: null, artifact_id: null, attachment_id: null, session_id: null, editable: false };
export const browserListing = (entry = browserEntry): BrowserListing => ({ space: 'uploads', session_id: 's', path: '', entries: [entry], truncated: false });
export const browserDocument = (entry = browserEntry, text = 'group,value\nA,10\n'): BrowserDocument => ({ name: entry.name, text, truncated: false, reason: '', sha256: entry.reference?.sha256 ?? 'b'.repeat(64) });
export const editableRun: RunDetail = { id: 'run-1', session_id: 's', skill_name: null, title: '目标任务', status: 'completed',
  sequence: 1, kind: 'agent', parent_run_id: null, request_key: null, termination_confirmed: true, exit_code: null,
  created_at: 1, updated_at: 1, finished_at: 1, retryable: true, editable: true, events: [], events_truncated: false, artifacts: [] };
