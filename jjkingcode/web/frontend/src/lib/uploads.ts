import schema from '@/generated/upload-response.schema.json';
import type { UploadResponse, UploadReply } from '@/generated/protocol';
import { compileLazy } from './ajv';
import { ApiError, apiRequest, getCsrfToken } from './api';

const validate = compileLazy<UploadResponse>(schema);

export function parseUploadResponse<T extends UploadResponse>(raw: unknown): T {
  if (!validate(raw)) throw new Error('上传失败，请重试。');
  return raw as T;
}

export async function uploadRequest<T extends UploadResponse>(path: string, options: RequestInit = {}): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  options.signal?.addEventListener('abort', abort, { once: true });
  if (options.signal?.aborted) controller.abort();
  const timer = setTimeout(abort, 30000);
  try { return parseUploadResponse<T>(await apiRequest<unknown>(path, { ...options, signal: controller.signal })); }
  finally { clearTimeout(timer); options.signal?.removeEventListener('abort', abort); }
}

export async function chunkHash(blob: Blob): Promise<string> {
  if (!crypto.subtle) throw new Error('当前环境不支持安全上传，请使用 HTTPS 或 localhost。');
  const checksum = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
  return [...new Uint8Array(checksum)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}

export function sendUploadChunk(id: string, number: number, blob: Blob, checksum: string,
                                signal: AbortSignal, progress: (bytes: number) => void): Promise<UploadReply> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    const clean = () => signal.removeEventListener('abort', abort);
    xhr.open('PUT', `/api/uploads/${encodeURIComponent(id)}/chunks/${number}`);
    xhr.timeout = 60000;
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.setRequestHeader('X-Chunk-SHA256', checksum);
    const csrf = getCsrfToken();
    if (csrf) xhr.setRequestHeader('X-CSRF-Token', csrf);
    xhr.upload.onprogress = (event) => progress(Math.min(blob.size, event.loaded));
    xhr.onload = () => {
      clean();
      try {
        const body: unknown = JSON.parse(xhr.responseText);
        if (xhr.status < 200 || xhr.status >= 300) {
          const value = body as { error?: unknown; code?: unknown };
          throw new ApiError(typeof value?.error === 'string' ? value.error : `上传失败（${xhr.status}）`, xhr.status,
            typeof value?.code === 'string' ? value.code : undefined);
        }
        const reply = parseUploadResponse<UploadReply>(body);
        if (!('intent' in reply)) throw new Error('上传状态异常，请重试。');
        resolve(reply);
      } catch (error) { reject(error); }
    };
    xhr.onerror = () => { clean(); reject(new Error('上传连接中断，请重试。')); };
    xhr.ontimeout = () => { clean(); reject(new Error('上传超时，请重试。')); };
    xhr.onabort = () => { clean(); reject(new DOMException('Upload aborted', 'AbortError')); };
    signal.addEventListener('abort', abort, { once: true });
    if (signal.aborted) { clean(); reject(new DOMException('Upload aborted', 'AbortError')); return; }
    xhr.send(blob);
  });
}
