import Ajv2020 from 'ajv/dist/2020';
import schema from '@/generated/trajectory.schema.json';
import type { TrajectorySnapshot } from '@/generated/protocol';

const validate = new Ajv2020({ allErrors: true, strict: true }).compile<TrajectorySnapshot>(schema);

export function parseTrajectory(raw: unknown, sessionId: string | null): TrajectorySnapshot {
  if (!validate(raw)) throw new Error('执行轨迹不符合当前协议，请刷新工作台。');
  if (raw.session_id !== sessionId) throw new Error('执行轨迹不属于当前对话。');
  return raw;
}
