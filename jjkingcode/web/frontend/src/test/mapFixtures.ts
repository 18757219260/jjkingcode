import type { MapPacketInfo } from '@/generated/protocol';

export function mapPacket(number = 1, sid = 's'): MapPacketInfo {
  const id = number.toString(16).padStart(32, '0'), sha = number.toString(16).repeat(64).slice(0, 64);
  return { reference: { packet_id: id, sha256: sha }, session_id: sid, label: '地图范围',
    feature_count: 1, vertex_count: 1, size_bytes: 500, created_at: 1,
    packet_file: { kind: 'data', id, sha256: sha },
    aoi_file: { kind: 'data', id: (number + 100).toString(16).padStart(32, '0'), sha256: 'f'.repeat(64) } };
}
export function jsonMapResponse(value: unknown) {
  return { ok: true, status: 200, headers: new Headers({ 'Content-Type': 'application/json' }), json: async () => value } as Response;
}
export const mapPoint = { type: 'Point' as const, coordinates: [120, 30] };
