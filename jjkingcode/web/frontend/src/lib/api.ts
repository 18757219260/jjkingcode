export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) {
    super(message);
    this.name = 'ApiError';
  }
}

export function getCsrfToken(): string | null {
  const value = document.cookie.split('; ').find((part) => part.startsWith('ccsrf='));
  try { return value ? decodeURIComponent(value.slice(6)) : null; }
  catch { return null; }
}

const FIELD_LABELS: Record<string, string> = {
  name: '名称',
  description: '摘要',
  type: '类型',
  scope: '作用域',
  content: '内容',
  identifier: '插件标识',
  command: '启动命令',
  args: '参数',
  url: '服务地址',
  raw_json: 'JSON 配置',
  subject: '任务标题',
  status: '状态',
  text: '目标内容',
  max_auto_turns: '自动推进轮次',
  focus: '保留重点',
  feedback: '修改意见',
  question: '侧问内容',
  provider: '模型服务商',
  q: '搜索关键词',
  query: '搜索关键词',
};

const VALIDATION_REASONS: Record<string, string> = {
  string_too_short: '不能为空',
  string_too_long: '长度超出限制',
  too_long: '数量超出限制',
  literal_error: '取值不在允许范围内',
  greater_than_equal: '数值过小',
  less_than_equal: '数值过大',
  missing: '为必填项',
};

function formatInvalidRequest(details: unknown): string | null {
  if (!Array.isArray(details) || details.length === 0) return null;
  const parts: string[] = [];
  for (const item of details.slice(0, 3)) {
    if (typeof item !== 'object' || item === null) continue;
    const rec = item as Record<string, unknown>;
    const rawField = Array.isArray(rec.field) ? String(rec.field[rec.field.length - 1] ?? '') : '';
    const rawType = typeof rec.type === 'string' ? rec.type : '';
    const field = FIELD_LABELS[rawField] ?? rawField;
    const reason = VALIDATION_REASONS[rawType] ?? '格式不正确';
    parts.push(field ? `${field}${reason}` : reason);
  }
  return parts.length ? `参数校验未通过：${parts.join('；')}` : null;
}

export async function apiRequest<T = unknown>(url: string, options: RequestInit = {}): Promise<T> {
  const target = new URL(url, location.origin);
  if (target.origin !== location.origin || !target.pathname.startsWith('/api/')) {
    throw new Error('请求地址无效。');
  }
  const headers = new Headers(options.headers);
  headers.set('Accept', headers.get('Accept') ?? 'application/json');
  if (options.body !== undefined && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
  if (['POST', 'PUT', 'PATCH', 'DELETE'].includes((options.method ?? 'GET').toUpperCase())) {
    const token = getCsrfToken();
    if (token) headers.set('X-CSRF-Token', token);
  }
  const response = await fetch(target, { ...options, headers, credentials: 'same-origin' });
  if (!response.ok) {
    let message = `请求失败（${response.status}）`;
    let code: string | undefined;
    try {
      const body: unknown = await response.json();
      if (typeof body === 'object' && body !== null) {
        const value = body as Record<string, unknown>;
        if (typeof value.error === 'string') {
          message = value.error === 'invalid request'
            ? (formatInvalidRequest(value.details) ?? '请求参数无效，请检查输入内容。')
            : value.error;
        }
        if (typeof value.code === 'string') code = value.code;
      }
    } catch { /* A proxy may return a non-JSON error; do not render its HTML. */ }
    throw new ApiError(message, response.status, code);
  }
  return response.headers.get('Content-Type')?.includes('application/json')
    ? response.json() as Promise<T> : response.text() as Promise<T>;
}
