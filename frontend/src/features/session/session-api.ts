const SESSION_URL = '/api/v1/session';
const REQUEST_TIMEOUT_MS = 8_000;

export type ActiveSession = { expiresAt: number; csrf: string };
export type SessionResult =
  | { kind: 'active'; session: ActiveSession }
  | { kind: 'missing' | 'ended' | 'unavailable' | 'error' };
export type SessionAction = 'restore' | 'start' | 'continue' | 'end';

export async function requestSession(action: SessionAction, csrf?: string): Promise<SessionResult> {
  const method = action === 'restore' ? 'GET' : action === 'end' ? 'DELETE' : 'POST';
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  try {
    const response = await fetch(action === 'continue' ? `${SESSION_URL}/activity` : SESSION_URL, {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
      redirect: 'error',
      signal: controller.signal,
      headers: csrf ? { 'X-DocMind-CSRF': csrf } : undefined,
    });
    if (response.status === 401) return { kind: 'missing' };
    if (response.status === 204 && action === 'end') return { kind: 'ended' };
    if (response.status === 408 || response.status === 429 || response.status >= 500) {
      return { kind: 'unavailable' };
    }
    if (!response.ok || action === 'end') return { kind: 'error' };

    const data = await response.json().catch(() => null);
    const expiresAt = typeof data?.expires_at === 'string' ? Date.parse(data.expires_at) : NaN;
    if (
      data?.status !== 'active' ||
      !Number.isFinite(expiresAt) ||
      typeof data.csrf_token !== 'string' ||
      !/^[A-Za-z0-9_-]{43}$/.test(data.csrf_token)
    ) {
      return { kind: 'error' };
    }
    return { kind: 'active', session: { expiresAt, csrf: data.csrf_token } };
  } catch {
    return { kind: 'unavailable' };
  } finally {
    clearTimeout(timeout);
  }
}

export async function withSessionLock<T>(operation: () => Promise<T>): Promise<T> {
  return navigator.locks
    ? navigator.locks.request('docmind-session-v1', { signal: AbortSignal.timeout(12_000) }, operation)
    : operation();
}
