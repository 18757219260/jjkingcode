import Ajv2020 from 'ajv/dist/2020';
import schema from '@/generated/file-browser.schema.json';
import type { FileBrowserResponse } from '@/generated/protocol';
import { apiRequest } from './api';

const validate = new Ajv2020({ strict: true }).compile<FileBrowserResponse>(schema);

export async function fileRequest<T extends FileBrowserResponse>(url: string, options: RequestInit = {}): Promise<T> {
  const value: unknown = await apiRequest(url, options);
  if (!validate(value)) throw new Error('文件浏览响应不符合当前协议，请刷新后重试。');
  return value as T;
}

export function fileBrowserUrl(sid: string, space: 'session' | 'uploads', path: string, action = ''): string {
  const query = new URLSearchParams({ space, path });
  return `/api/session-files/${encodeURIComponent(sid)}${action ? '/' + action : ''}?${query}`;
}
