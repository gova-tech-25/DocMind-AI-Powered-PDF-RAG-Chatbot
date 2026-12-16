import type { MetricsResult, MetricsTarget } from './query-metrics-api';

export type MetricsState = MetricsResult | { kind: 'loading' | 'busy' };
const MAX_ACTIVE_READS = 3;
const MAX_RECORDS = 32;

export class MetricsCache {
  private readonly entries = new Map<string, MetricsState>();
  private readonly listeners = new Set<() => void>();
  private lifetime?: AbortController;
  private active = 0;

  constructor(private readonly read: (target: MetricsTarget, signal: AbortSignal) => Promise<MetricsResult>,
              private readonly current: () => boolean) {}

  connect = () => {
    const lifetime = new AbortController();
    this.lifetime = lifetime;
    return () => {
      lifetime.abort();
      this.entries.clear();
      this.active = 0;
    };
  };

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  private key(target: MetricsTarget) {
    return `${target.id}:${target.mode}`;
  }

  get = (target: MetricsTarget) => this.entries.get(this.key(target));

  invalidate = (target: MetricsTarget) => {
    if (this.entries.delete(this.key(target))) this.listeners.forEach(listener => listener());
  };

  private set(key: string, state: MetricsState) {
    this.entries.set(key, state);
    if (this.entries.size > MAX_RECORDS) {
      for (const [old, entry] of this.entries) {
        if (old !== key && entry.kind !== 'loading') {
          this.entries.delete(old);
          break;
        }
      }
    }
    this.listeners.forEach(listener => listener());
  }

  async load(target: MetricsTarget, retry = false) {
    const signal = this.lifetime?.signal;
    if (!signal || signal.aborted || !this.current()) return;
    const key = this.key(target);
    const previous = this.entries.get(key);
    if (previous && (!retry || previous.kind === 'loading' || previous.kind === 'ready' || previous.kind === 'unsupported')) return;
    if (this.active >= MAX_ACTIVE_READS) {
      this.set(key, { kind: 'busy' });
      return;
    }
    this.active++;
    const pending = { kind: 'loading' } as const;
    this.set(key, pending);
    try {
      const result = await this.read(target, signal);
      if (!signal.aborted && this.current() && this.entries.get(key) === pending) this.set(key, result);
    } catch {
      if (!signal.aborted && this.current() && this.entries.get(key) === pending) this.set(key, { kind: 'error' });
    } finally {
      if (!signal.aborted) this.active--;
    }
  }
}
