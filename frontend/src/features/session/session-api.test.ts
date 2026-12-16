import { afterEach, describe, expect, it, vi } from 'vitest';
import { requestSession } from './session-api';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('anonymous session transport', () => {
  it('uses bodyless same-origin no-store requests and sends CSRF only when supplied', async () => {
    const csrf = 'A'.repeat(43);
    const date = '2026-12-16T11:00:00Z';
    const fetch = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ status: 'active', expires_at: date, csrf_token: csrf })))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal('fetch', fetch);
    expect(await requestSession('restore')).toEqual({ kind: 'active', session: { expiresAt: Date.parse(date), csrf } });
    expect(await requestSession('end', csrf)).toEqual({ kind: 'ended' });
    expect(fetch.mock.calls).toEqual([
      ['/api/v1/session', { method: 'GET', credentials: 'same-origin', cache: 'no-store', redirect: 'error',
        signal: expect.any(AbortSignal), headers: undefined }],
      ['/api/v1/session', { method: 'DELETE', credentials: 'same-origin', cache: 'no-store', redirect: 'error',
        signal: expect.any(AbortSignal), headers: { 'X-DocMind-CSRF': csrf } }],
    ]);
  });

  it.each([
    [401, 'missing'],
    [403, 'error'],
    [429, 'unavailable'],
    [503, 'unavailable'],
  ])('maps HTTP %i without surfacing a response error body', async (status, kind) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('private fixture', { status })));
    expect(await requestSession('restore')).toEqual({ kind });
  });

  it('rejects malformed success data rather than restoring it', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({
      status: 'active', expires_at: '2026-12-16T11:00:00Z', csrf_token: 'invalid',
    }))));
    expect(await requestSession('restore')).toEqual({ kind: 'error' });
  });
});
