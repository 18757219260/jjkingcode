import type { ValidateFunction } from 'ajv/dist/2020';
import schema from '@/generated/server-event.schema.json';
import type { ServerEvent } from '@/generated/protocol';
import { getAjv } from './ajv';

type BranchDef = { properties?: { type?: { const?: string } } };
const defs = (schema.$defs ?? {}) as Record<string, BranchDef>;
const refByType = new Map<string, string>();
for (const entry of schema.oneOf ?? []) {
  const ref = (entry as { $ref?: string }).$ref;
  if (!ref?.startsWith('#/$defs/')) continue;
  const defName = ref.slice('#/$defs/'.length);
  const eventType = defs[defName]?.properties?.type?.const;
  if (typeof eventType === 'string') refByType.set(eventType, ref);
}
const branchValidators = new Map<string, ValidateFunction>();

function validatorFor(type: string): ValidateFunction | null {
  const cached = branchValidators.get(type);
  if (cached) return cached;
  const ref = refByType.get(type);
  if (!ref) return null;
  const compiled = getAjv().compile({ $schema: schema.$schema, $defs: schema.$defs, $ref: ref });
  branchValidators.set(type, compiled);
  return compiled;
}

export function parseServerEvent(raw: unknown): ServerEvent {
  if (typeof raw !== 'object' || raw === null || !('type' in raw) || typeof raw.type !== 'string') {
    throw new Error('消息格式异常，请刷新页面。');
  }
  const validate = validatorFor(raw.type);
  if (!validate || !validate(raw)) throw new Error('消息格式异常，请刷新页面。');
  const event = raw as ServerEvent;
  if (event.type === 'ui_snapshot') {
    const snapshot = event.data;
    if (event.session_id !== snapshot.session_id || event.event_stream !== snapshot.event_stream ||
        event.event_cursor !== snapshot.event_cursor || snapshot.state.session_id !== snapshot.session_id ||
        snapshot.state.event_stream !== snapshot.event_stream || snapshot.state.event_cursor !== snapshot.event_cursor) {
      throw new Error('对话同步状态异常，请刷新页面。');
    }
  }
  return event;
}
