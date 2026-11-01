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

export async function apiRequest<T = unknown>(url: string, options: RequestInit = {}): Promise<T> {
  const target = new URL(url, location.origin);
  if (target.origin !== location.origin || !target.pathname.startsWith('/api/')) {
    throw new Error('API 请求必须指向当前工作台。');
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
        if (typeof value.error === 'string') message = value.error;
        if (typeof value.code === 'string') code = value.code;
      }
    } catch { /* A proxy may return a non-JSON error; do not render its HTML. */ }
    throw new ApiError(message, response.status, code);
  }
  return response.headers.get('Content-Type')?.includes('application/json')
    ? response.json() as Promise<T> : response.text() as Promise<T>;
}
