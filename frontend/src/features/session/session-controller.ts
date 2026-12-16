import {
  requestSession,
  withSessionLock,
  type ActiveSession,
  type SessionAction,
  type SessionResult,
} from './session-api';

type Phase = 'loading' | 'ready' | 'active' | 'expired' | 'ended' | 'unavailable' | 'error';
export type SessionSnapshot = {
  phase: Phase;
  pending: SessionAction | null;
  notice?: 'continue' | 'end';
  expiresAt?: number;
  workspace: number;
};

const ACTIVITY_INTERVAL_MS = 60_000;
export type SessionSignal = 'changed' | 'continued';

export class SessionController {
  private snapshot: SessionSnapshot = { phase: 'loading', pending: null, workspace: 0 };
  private listeners = new Set<() => void>();
  private session?: ActiveSession;
  private pending?: Promise<void>;
  private reconcileAfterPending = false;
  private revision = 0;
  private lastActivity = -Infinity;
  private missingPhase: 'ready' | 'expired' | 'ended' = 'ready';

  constructor(
    private readonly notify: (signal: SessionSignal) => void,
    private readonly request = requestSession,
    private readonly lock = withSessionLock,
  ) {}

  getSnapshot = () => this.snapshot;

  resourceScope(workspace: number) {
    const revision = this.revision;
    const current = () => this.snapshot.phase === 'active' &&
      this.snapshot.workspace === workspace && this.revision === revision;
    return {
      current,
      writeHeaders: (): HeadersInit => {
        if (!current() || !this.session) throw new DOMException('Workspace changed', 'AbortError');
        return { 'X-DocMind-CSRF': this.session.csrf };
      },
      confirm: async () => {
        if (!current()) return false;
        await this.restore();
        return current();
      },
      invalidate: () => {
        if (current()) void this.restore('changed');
      },
    };
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  restore = (reason: 'passive' | 'changed' | 'deadline' = 'passive'): Promise<void> => {
    if (reason !== 'passive') this.revision++;
    if (reason !== 'passive' && this.snapshot.phase === 'active') {
      this.update({ phase: 'loading', expiresAt: undefined });
    }
    if (this.pending) {
      if (reason !== 'passive' || this.snapshot.pending !== 'restore') this.reconcileAfterPending = true;
      return this.pending;
    }
    return this.run('restore');
  };

  start = () =>
    this.pending ??
    (['ready', 'expired', 'ended'].includes(this.snapshot.phase) ? this.run('start') : Promise.resolve());

  end = () =>
    this.pending ?? (this.snapshot.phase === 'active' ? this.run('end') : Promise.resolve());

  continueSession = () =>
    this.pending ??
    (this.snapshot.phase === 'active' && performance.now() - this.lastActivity >= ACTIVITY_INTERVAL_MS
      ? this.run('continue')
      : Promise.resolve());

  private update(update: Partial<SessionSnapshot>) {
    this.snapshot = { ...this.snapshot, ...update };
    this.listeners.forEach(listener => listener());
  }

  private apply(result: SessionResult) {
    if (result.kind === 'active') {
      const sameSession = this.session?.csrf === result.session.csrf;
      if (!sameSession) this.lastActivity = -Infinity;
      this.session = result.session;
      this.missingPhase = 'expired';
      this.update({
        phase: 'active',
        expiresAt: result.session.expiresAt,
        workspace: this.snapshot.workspace + Number(!sameSession),
        notice: undefined,
      });
      return;
    }
    if (result.kind === 'missing' || result.kind === 'ended') {
      if (result.kind === 'ended') this.missingPhase = 'ended';
      this.session = undefined;
      this.lastActivity = -Infinity;
      this.update({ phase: this.missingPhase, expiresAt: undefined, notice: undefined });
      return;
    }
    this.update({ phase: result.kind, expiresAt: undefined, notice: undefined });
  }

  private async execute(action: SessionAction, revision: number) {
    const apply = (result: SessionResult) => {
      if (revision === this.revision) this.apply(result);
    };
    if (action === 'restore') {
      apply(await this.request('restore'));
      return;
    }
    // Refresh the cookie view while holding the lock, before issuing any mutation.
    // A different tab may have changed the session since this tab last rendered.
    const current = await this.request('restore');
    if (revision !== this.revision) return;
    if (action === 'start') {
      if (current.kind !== 'missing') {
        apply(current);
        return;
      }
    } else if (current.kind !== 'active' || current.session.csrf !== this.session?.csrf) {
      apply(current);
      return;
    }

    const result = await this.request(action, current.kind === 'active' ? current.session.csrf : undefined);
    if (revision !== this.revision) {
      if (result.kind === 'ended' || (action === 'start' && result.kind === 'active')) this.notify('changed');
      return;
    }
    if (result.kind === 'error' || result.kind === 'unavailable') {
      const recovered = await this.request('restore');
      if (revision !== this.revision) return;
      if (action === 'start' && recovered.kind === 'missing') {
        apply(result);
        return;
      }
      apply(recovered);
      if (recovered.kind === 'active') {
        if (action === 'end' || action === 'continue') this.update({ notice: action });
        if (action === 'start') this.notify('changed');
      } else if (recovered.kind === 'missing' && action === 'end') {
        this.notify('changed');
      }
      return;
    }

    if (action === 'start' && result.kind === 'missing') this.missingPhase = 'expired';
    apply(result);
    if (action === 'continue' && result.kind === 'active') {
      this.lastActivity = performance.now();
      this.notify('continued');
    } else if (result.kind === 'ended' || (action === 'start' && result.kind === 'active')) {
      this.notify('changed');
    }
  }

  private run(action: SessionAction): Promise<void> {
    const revision = this.revision;
    const task = Promise.resolve()
      .then(() => this.lock(() => this.execute(action, revision)))
      .catch(() => {
        if (revision === this.revision) this.apply({ kind: 'unavailable' });
      })
      .finally(() => {
        this.pending = undefined;
        this.update({ pending: null });
        if (this.reconcileAfterPending) {
          this.reconcileAfterPending = false;
          void this.restore();
        }
      });
    this.pending = task;
    this.update({ pending: action, notice: undefined });
    return task;
  }
}
