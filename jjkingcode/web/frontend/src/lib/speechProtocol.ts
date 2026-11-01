import Ajv2020 from 'ajv/dist/2020';
import schema from '@/generated/speech-event.schema.json';
import type { SpeechEvent } from '@/generated/protocol';

const validate = new Ajv2020({ strict: true }).compile<SpeechEvent>(schema);

export function parseSpeechEvent(raw: unknown): SpeechEvent {
  if (!validate(raw)) throw new Error('实时语音事件不符合当前协议，已停止连接。');
  return raw;
}
