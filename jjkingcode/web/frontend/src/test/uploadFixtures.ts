import type { UploadInfo, UploadLimits, UploadReply } from '@/generated/protocol';

export const uploadLimits: UploadLimits = { media_max_bytes: 8 * 1024 * 1024, data_max_bytes: 128 * 1024 * 1024,
  chunk_bytes: 4, active_intents: 4, queue_max_files: 10, parallel_uploads: 2, media_temp_bytes: 32 * 1024 * 1024,
  data_temp_bytes: 256 * 1024 * 1024, user_data_bytes: 512 * 1024 * 1024, ttl_seconds: 1800, assembly_reservation_factor: 2 };

export function uploadIntent(values: Partial<UploadInfo> = {}): UploadInfo {
  return { id: 'a'.repeat(32), session_id: 's', kind: 'media', filename: 'fixture.wav', content_type: 'audio/wav',
    size_bytes: 9, expected_sha256: null, sha256: null, chunk_hashes: [], chunk_size: 4, chunk_count: 3,
    asset_id: 'b'.repeat(32), status: 'uploading', received_bytes: 0, parts: [], created_at: 1, updated_at: 1,
    expires_at: 1801, error: '', ...values };
}
export function uploadReply(intent: UploadInfo, complete = false): UploadReply {
  const current = { ...intent, ...(complete ? { status: 'completed' as const, sha256: 'c'.repeat(64), received_bytes: intent.size_bytes, parts: [] } : {}) };
  return { intent: current, attachment: complete && current.kind === 'media' ? {
    id: current.asset_id, session_id: current.session_id, filename: current.filename, content_type: current.content_type,
    size: current.size_bytes, status: 'uploaded_pending', text: null, metadata: {},
  } : null, asset: complete && current.kind === 'data' ? {
    id: current.asset_id, session_id: current.session_id, filename: current.filename, content_type: current.content_type,
    size_bytes: current.size_bytes, sha256: 'c'.repeat(64), scope: 'upload', metadata: {}, created_at: 1,
  } : null };
}
