import schema from '@/generated/speech-event.schema.json';
import type { SpeechEvent } from '@/generated/protocol';
import { compileLazy } from './ajv';
import { apiRequest } from './api';

export const SPEECH_SETTING = 'speech_backend';
export const SPEECH_SAMPLE_RATE = 16000;
export const SPEECH_MAX_SECONDS = 900;
export const SPEECH_MAX_SEGMENTS = 1024;
export const SPEECH_MAX_TEXT_CHARS = 32768;
export const SPEECH_MAX_TRANSCRIPT_CHARS = 128000;
export const speechModes = {
  recording: { setting: 'speech_recording_backend', label: '录音转写服务' },
  live: { setting: 'speech_live_backend', label: '实时语音服务' },
} as const;
export type SpeechMode = keyof typeof speechModes;

export type CredentialFieldMeta = {
  name: string;
  label: string;
  secret: boolean;
  required: boolean;
  placeholder?: string;
  default?: string;
  configured: boolean;
};

export type SpeechBackend = {
  id: string;
  label: string;
  cloud: boolean;
  configured: boolean;
  sdk_available: boolean;
  ready: boolean;
  reason?: string | null;
  supports_live?: boolean;
  supports_file?: boolean;
  supports_partial?: boolean;
  hotword_mode?: 'prompt' | 'vocabulary' | 'keywords' | 'none';
  hotword_limit?: number;
  reused_llm_key?: boolean;
  reuse_llm_enabled?: boolean;
  llm_key_available?: boolean;
  reuse_llm_provider?: string | null;
  target_endpoint?: string;
  target_fingerprint?: string;
  cloud_consent_granted?: boolean;
  verified?: boolean;
  file_engine?: string;
  model_field?: string | null;
  model_options?: string[];
  active_model?: string;
  credential_fields?: CredentialFieldMeta[];
};

export type HotwordPackMeta = { id: string; label: string; count: number };
export type HotwordState = {
  packs: HotwordPackMeta[];
  selected_packs: string[];
  custom_terms: string[];
  custom_count: number;
  send_custom_to_cloud: boolean;
  effective_count: number;
};

export type SpeechCapabilities = {
  selected?: string | null;
  backends?: SpeechBackend[];
  local_file_engine?: string;
  hotwords?: HotwordState;
  cloud_consent_required?: boolean;
  recording?: { selected: string | null; backends: SpeechBackend[] };
  live?: { selected: string | null; backends: SpeechBackend[] };
};

export function speechCapabilitiesPath(sid: string) {
  return `/api/speech/capabilities?session_id=${encodeURIComponent(sid)}`;
}

export function localRecordingFallback(caps: SpeechCapabilities): SpeechBackend | undefined {
  const active = caps.backends?.find((item) => item.id === caps.selected);
  if (!active?.cloud || active.supports_file !== false) return undefined;
  return caps.recording?.backends.find((item) => !item.cloud && item.supports_file && item.ready);
}

export class RecordingUnavailable extends Error {
  constructor(message: string, readonly local?: SpeechBackend) { super(message); }
}

export async function readySpeechBackend(sid: string, mode: SpeechMode): Promise<SpeechBackend> {
  const caps = await apiRequest<SpeechCapabilities>(speechCapabilitiesPath(sid));
  const modeInfo = caps[mode];
  if (modeInfo && (modeInfo.backends?.length || modeInfo.selected !== undefined)) {
    const backend = modeInfo.backends.find((item) => item.id === modeInfo.selected);
    if (backend) {
      if (!backend.ready) throw new Error(backend.reason || `${backend.label}未就绪，请检查设置。`);
      return backend;
    }
    if (mode === 'recording' && caps.selected) {
      const liveSelected = caps.backends?.find((item) => item.id === caps.selected);
      if (liveSelected && liveSelected.supports_file === false) {
        const local = localRecordingFallback(caps);
        throw new RecordingUnavailable(`${liveSelected.label}仅支持实时说话，不支持录音文件。`, local);
      }
    }
    throw new Error(`请先在设置中选择${speechModes[mode].label}。`);
  }
  const unified = caps.backends?.find((item) => item.id === caps.selected);
  if (!unified) throw new Error('请先在设置中选择语音引擎。');
  if (!unified.ready) throw new Error(unified.reason || `${unified.label}未就绪，请检查设置。`);
  return unified;
}

export async function saveSpeechCredentials(
  sid: string,
  backendId: string,
  credentials: Record<string, string>,
  activate = true,
  confirmCloudTarget = false,
  targetFingerprint?: string,
): Promise<SpeechCapabilities> {
  return apiRequest<SpeechCapabilities>(`/api/speech/credentials/${encodeURIComponent(backendId)}`, {
    method: 'PUT',
    body: JSON.stringify({
      session_id: sid,
      credentials,
      activate,
      confirm_cloud_target: confirmCloudTarget,
      target_fingerprint: targetFingerprint,
    }),
  });
}

export async function deleteSpeechCredentials(sid: string, backendId: string): Promise<SpeechCapabilities> {
  return apiRequest<SpeechCapabilities>(
    `/api/speech/credentials/${encodeURIComponent(backendId)}?session_id=${encodeURIComponent(sid)}`,
    { method: 'DELETE' },
  );
}

const validate = compileLazy<SpeechEvent>(schema);

export function parseSpeechEvent(raw: unknown): SpeechEvent {
  if (!validate(raw)) throw new Error('语音连接异常，已停止。');
  return raw;
}
