const TOKEN_KEY = 'sf_supervisor_token';
const WORKER_TOKEN_KEY = 'sf_worker_token';

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string | null): void {
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
}

export function getWorkerToken(): string | null {
  return localStorage.getItem(WORKER_TOKEN_KEY);
}

export function setWorkerToken(token: string | null): void {
  if (token) {
    localStorage.setItem(WORKER_TOKEN_KEY, token);
  } else {
    localStorage.removeItem(WORKER_TOKEN_KEY);
  }
}

export async function workerApiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (options.body && !(options.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const token = getWorkerToken();
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  const res = await fetch(path, { ...options, headers });
  if (!res.ok) {
    let payload: Record<string, unknown> = {};
    try {
      const json = await res.json();
      payload = (json && typeof json.detail === 'object' ? json.detail : json) || {};
    } catch {
      payload = { code: `http_${res.status}` };
    }
    throw new ApiError(res.status, payload);
  }
  return res.json() as Promise<T>;
}

export class ApiError extends Error {
  status: number;
  detail: Record<string, unknown>;

  constructor(status: number, detail: Record<string, unknown>) {
    super(String(detail.message || detail.code || `HTTP ${status}`));
    this.status = status;
    this.detail = detail;
  }
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
  requireAuth = true,
): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  if (requireAuth) {
    const token = getToken();
    if (token) {
      headers.set('Authorization', `Bearer ${token}`);
    }
  }

  const res = await fetch(path, { ...options, headers });
  if (!res.ok) {
    let payload: Record<string, unknown> = {};
    try {
      const json = await res.json();
      payload = (json && typeof json.detail === 'object' ? json.detail : json) || {};
    } catch {
      payload = { code: `http_${res.status}` };
    }
    throw new ApiError(res.status, payload);
  }
  return res.json() as Promise<T>;
}
