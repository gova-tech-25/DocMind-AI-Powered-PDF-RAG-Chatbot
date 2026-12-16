import { afterEach, describe, expect, it, vi } from 'vitest';
import { MetricsCache } from './metrics-cache';
import { createMetricsReader, metricsTarget, type MetricsResult, type MetricsTarget } from './query-metrics-api';

const conversation = 'chat_' + 'a'.repeat(32);
const target = { id: '149954cf-039f-450e-bb3b-841bc09b30ff', mode: 'retrieval' } as const;
const metrics = { version: 1, mode: 'retrieval', status: 'complete', embed_ms: 0, retrieval_ms: null,
  end_to_end_ms: 12.38, evidence_retrieved: 0 } as const;
const ready = { kind: 'ready', metrics } as const;
const reply = (value: unknown) => new Response(JSON.stringify(value));

afterEach(() => {
  vi.unstubAllGlobals();
});

function scope() {
  return { current: vi.fn(() => true), invalidate: vi.fn(), confirm: vi.fn(), writeHeaders: vi.fn() };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

describe('owner query metrics contract', () => {
  it('uses a passive cookie request and binds the UUID through the header', async () => {
    const fetch = vi.fn().mockResolvedValue(reply(metrics));
    vi.stubGlobal('fetch', fetch);
    const owner = scope();
    const result = await createMetricsReader(conversation, owner)(target, new AbortController().signal);
    expect(result).toEqual(ready);
    expect(fetch).toHaveBeenCalledWith(`/api/v1/session/conversations/${conversation}/query/metrics`, {
      signal: expect.any(AbortSignal), credentials: 'same-origin', cache: 'no-store', redirect: 'error',
      headers: { 'X-DocMind-Query-Id': target.id },
    });
    expect(owner.writeHeaders).not.toHaveBeenCalled();
    expect(metricsTarget('legacy-id', 'retrieval')).toBeUndefined();
    expect(metricsTarget(target.id, undefined)).toBeUndefined();
  });

  it('allows one delayed retry on 404 and keeps server zeroes', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(new Response(null, { status: 404 })).mockResolvedValueOnce(reply(metrics));
    vi.stubGlobal('fetch', fetch);
    expect(await createMetricsReader(conversation, scope())(target, new AbortController().signal)).toEqual(ready);
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it('ends persistent 404s without polling or treating absence as expiry', async () => {
    const owner = scope();
    const fetch = vi.fn().mockImplementation(() => Promise.resolve(new Response(null, { status: 404 })));
    vi.stubGlobal('fetch', fetch);
    expect(await createMetricsReader(conversation, owner)(target, new AbortController().signal)).toEqual({ kind: 'unavailable' });
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(owner.invalidate).not.toHaveBeenCalled();
  });

  it.each([
    [{ ...metrics, mode: 'generation' }, 'error'],
    [{ ...metrics, version: 2 }, 'unsupported'],
    [{ ...metrics, evidence_in_prompt: 2 }, 'error'],
    [{ ...metrics, end_to_end_ms: -1 }, 'error'],
  ])('rejects contradictory or unsupported response %j', async (payload, kind) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(payload)));
    expect(await createMetricsReader(conversation, scope())(target, new AbortController().signal)).toEqual({ kind });
  });

  it('invalidates only the current workspace on 401', async () => {
    const owner = scope();
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 401 })));
    expect(await createMetricsReader(conversation, owner)(target, new AbortController().signal)).toEqual({ kind: 'unavailable' });
    expect(owner.invalidate).toHaveBeenCalledOnce();
  });
});

describe('conversation-local metrics cache', () => {
  it('deduplicates pending and completed reads by request and mode', async () => {
    const pending = deferred<MetricsResult>();
    const read = vi.fn(() => pending.promise);
    const cache = new MetricsCache(read, () => true);
    const disconnect = cache.connect();
    const first = cache.load(target);
    await cache.load(target);
    expect(cache.get(target)?.kind).toBe('loading');
    pending.resolve(ready);
    await first;
    await cache.load(target);
    expect(read).toHaveBeenCalledOnce();
    expect(cache.get(target)).toEqual(ready);
    expect(cache.get({ ...target, mode: 'generation' })).toBeUndefined();
    disconnect();
  });

  it('bounds active reads and drops an obsolete response even if the sender ignores abort', async () => {
    const pending = deferred<MetricsResult>();
    const read = vi.fn<[MetricsTarget, AbortSignal], Promise<MetricsResult>>(() => pending.promise);
    const cache = new MetricsCache(read, () => true);
    const disconnect = cache.connect();
    const tasks = [1, 2, 3, 4].map(index => cache.load({ ...target, id: target.id.slice(0, -1) + index }));
    expect(read).toHaveBeenCalledTimes(3);
    expect(cache.get({ ...target, id: target.id.slice(0, -1) + '4' })?.kind).toBe('busy');
    disconnect();
    expect(read.mock.calls.every(([, signal]) => signal.aborted)).toBe(true);
    pending.resolve(ready);
    await Promise.all(tasks);
    expect(cache.get({ ...target, id: target.id.slice(0, -1) + '1' })).toBeUndefined();
  });

  it('does not publish an older read after the same ID runs again', async () => {
    const old = deferred<MetricsResult>();
    const read = vi.fn().mockReturnValueOnce(old.promise).mockResolvedValueOnce(ready);
    const cache = new MetricsCache(read, () => true);
    const disconnect = cache.connect();
    const first = cache.load(target);
    cache.invalidate(target);
    await cache.load(target);
    old.resolve({ kind: 'unavailable' });
    await first;
    expect(cache.get(target)).toEqual(ready);
    disconnect();
  });
});
