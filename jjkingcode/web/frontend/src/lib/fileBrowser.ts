import schema from '@/generated/file-browser.schema.json';
import type { FileBrowserResponse } from '@/generated/protocol';
import { compileLazy } from './ajv';
import { apiRequest } from './api';

const validate = compileLazy<FileBrowserResponse>(schema);

export async function fileRequest<T extends FileBrowserResponse>(url: string, options: RequestInit = {}): Promise<T> {
  const value: unknown = await apiRequest(url, options);
  if (!validate(value)) throw new Error('文件列表加载失败，请刷新重试。');
  return value as T;
}

export function fileBrowserUrl(sid: string, space: 'session' | 'uploads', path: string, action = ''): string {
  const query = new URLSearchParams({ space, path });
  return `/api/session-files/${encodeURIComponent(sid)}${action ? '/' + action : ''}?${query}`;
}
