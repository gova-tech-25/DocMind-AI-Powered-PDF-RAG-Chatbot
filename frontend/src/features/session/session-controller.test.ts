import { describe, expect, it, vi } from 'vitest';
import type { SessionAction, SessionResult } from './session-api';
import { SessionController } from './session-controller';

const missing = { kind: 'missing' } as const;
const active = (csrf = 'session-one', expiresAt = 3_600_000): SessionResult => (
  { kind: 'active', session: { csrf, expiresAt } }
);

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

function setup(...results: (SessionResult | Promise<SessionResult>)[]) {
  const request = vi.fn<[SessionAction, string?], Promise<SessionResult>>();
  for (const result of results) request.mockImplementationOnce(() => Promise.resolve(result));
  request.mockRejectedValue(new Error('Unexpected request'));
  const notify = vi.fn();
  const controller = new SessionController(notify, request, work => work());
  return { controller, notify, request };
}

describe('anonymous session controller', () => {
  it('fences resource responses and CSRF headers after a session identity change', async () => {
    const { controller } = setup(active(), active('session-two'));
    await controller.restore();
    const scope = controller.resourceScope(controller.getSnapshot().workspace);
    expect(scope.writeHeaders()).toEqual({ 'X-DocMind-CSRF': 'session-one' });
    expect(await scope.confirm()).toBe(false);
    expect(() => scope.writeHeaders()).toThrow('Workspace changed');
  });

  it('restores passively and combines repeated starts into one create request', async () => {
    const { controller, request } = setup(missing, missing, active());
    await controller.restore();
    expect(controller.getSnapshot().phase).toBe('ready');
    const first = controller.start();
    expect(controller.start()).toBe(first);
    await first;
    expect(request.mock.calls).toEqual([['restore'], ['restore'], ['start', undefined]]);
    expect(controller.getSnapshot()).toMatchObject({ phase: 'active', expiresAt: 3_600_000 });
    expect(controller.getSnapshot()).not.toHaveProperty('csrf');
  });

  it('restores a peer session during bootstrap without sending a second create', async () => {
    const { controller, request } = setup(missing, active());
    await controller.restore();
    await controller.start();
    expect(request.mock.calls).toEqual([['restore'], ['restore']]);
    expect(controller.getSnapshot().phase).toBe('active');
  });

  it.each(['changed', 'deadline'] as const)('discards a delayed restore after a %s signal', async (signal) => {
    const late = deferred<SessionResult>();
    const final = deferred<SessionResult>();
    const { controller, request } = setup(active(), late.promise, final.promise);
    await controller.restore();
    const pending = controller.restore();
    await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(2));
    void controller.restore(signal);
    late.resolve(active());
    await pending;
    expect(controller.getSnapshot().phase).toBe('loading');
    final.resolve(missing);
    await vi.waitFor(() => expect(controller.getSnapshot().phase).toBe('expired'));
  });

  it('uses transient CSRF for authenticated operations and announces verified termination', async () => {
    const { controller, notify, request } = setup(active(), active(), { kind: 'ended' }, missing);
    await controller.restore();
    await controller.end();
    await controller.restore();
    expect(request.mock.calls).toEqual([['restore'], ['restore'], ['end', 'session-one'], ['restore']]);
    expect(controller.getSnapshot()).toMatchObject({ phase: 'ended', expiresAt: undefined });
    expect(notify.mock.calls).toEqual([['changed']]);
  });

  it('never directs an old end intent at a different session', async () => {
    const { controller, request } = setup(active(), active('session-two'));
    await controller.restore();
    const originalWorkspace = controller.getSnapshot().workspace;
    await controller.end();
    expect(request.mock.calls).toEqual([['restore'], ['restore']]);
    expect(controller.getSnapshot()).toMatchObject({ phase: 'active', workspace: originalWorkspace + 1 });
  });

  it('reconciles an ambiguous create response without sending a second mutation', async () => {
    const { controller, request } = setup(missing, missing, { kind: 'unavailable' }, active());
    await controller.restore();
    await controller.start();
    expect(request.mock.calls).toEqual([['restore'], ['restore'], ['start', undefined], ['restore']]);
    expect(controller.getSnapshot().phase).toBe('active');
  });

  it('keeps an unavailable response distinct from expiry and never creates automatically', async () => {
    const { controller, request } = setup(active(), { kind: 'unavailable' }, missing);
    await controller.restore();
    await controller.restore('deadline');
    expect(controller.getSnapshot().phase).toBe('unavailable');
    await controller.start();
    await controller.restore();
    expect(controller.getSnapshot().phase).toBe('expired');
    expect(request.mock.calls).toEqual([['restore'], ['restore'], ['restore']]);
  });

  it('reports an unconfirmed end when the server still returns an active session', async () => {
    const { controller, notify } = setup(active(), active(), { kind: 'unavailable' }, active());
    await controller.restore();
    await controller.end();
    expect(controller.getSnapshot()).toMatchObject({ phase: 'active', notice: 'end' });
    expect(notify).not.toHaveBeenCalled();
  });

  it('coalesces explicit activity without renewing on a passive restore', async () => {
    const { controller, request, notify } = setup(active(), active(), active('session-one', 4_000_000), active());
    await controller.restore();
    await controller.continueSession();
    expect(controller.getSnapshot().expiresAt).toBe(4_000_000);
    await controller.continueSession();
    await controller.restore();
    expect(request.mock.calls).toEqual([['restore'], ['restore'], ['continue', 'session-one'], ['restore']]);
    expect(notify.mock.calls).toEqual([['continued']]);
  });
});
