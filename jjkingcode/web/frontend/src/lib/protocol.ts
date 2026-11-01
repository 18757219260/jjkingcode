import Ajv2020 from 'ajv/dist/2020';
import schema from '@/generated/server-event.schema.json';
import type { ServerEvent } from '@/generated/protocol';

const validate = new Ajv2020({ allErrors: true, strict: true }).compile<ServerEvent>(schema);

export function parseServerEvent(raw: unknown): ServerEvent {
  if (!validate(raw)) throw new Error('服务端事件不符合当前协议，请刷新工作台。');
  if (raw.type === 'ui_snapshot') {
    const snapshot = raw.data;
    if (raw.session_id !== snapshot.session_id || raw.event_stream !== snapshot.event_stream ||
        raw.event_cursor !== snapshot.event_cursor || snapshot.state.session_id !== snapshot.session_id ||
        snapshot.state.event_stream !== snapshot.event_stream || snapshot.state.event_cursor !== snapshot.event_cursor) {
      throw new Error('会话快照与事件水位不一致。');
    }
  }
  return raw;
}
