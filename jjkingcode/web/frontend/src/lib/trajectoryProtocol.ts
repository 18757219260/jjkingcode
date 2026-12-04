import schema from '@/generated/trajectory.schema.json';
import type { TrajectorySnapshot } from '@/generated/protocol';
import { compileLazy } from './ajv';

const validate = compileLazy<TrajectorySnapshot>(schema);

export function parseTrajectory(raw: unknown, sessionId: string | null): TrajectorySnapshot {
  if (!validate(raw)) throw new Error('过程记录加载失败，请刷新页面。');
  if (raw.session_id !== sessionId) throw new Error('过程记录不属于当前对话。');
  return raw;
}
