import { describe, expect, it } from 'vitest';
import { windows, type AnalyticsResult, type BenchmarkMetric, type BenchmarkProfile, type Weekly } from './analytics-api';
import { compatible, distinctWeeks, formatRange, formatRate } from './analytics-model';

const benchmark: BenchmarkProfile = { profile: 'dense-r51', evaluator: 'dense-v1.0', pipeline: 'v1',
  dataset_versions: ['fixture-v1'], method: 'deterministic_fixture', metrics: [] };
const score: BenchmarkMetric = { metric: 'precision_at_k', split: 'held_out', k: 4, stratum: 0,
  unit: 'fraction', status: 'available', denominator: 20, value: 0.5, coverage: 1 };

function history(days: string[]): AnalyticsResult<Weekly>[] {
  return days.map((week_start_utc, index) => ({ kind: 'ready', data: {
    version: 1, storage: 'available', window: windows[index], week_start_utc,
    week_end_exclusive_utc: null, aggregation_cutoff_utc: null, volumes: [], rates: [], distributions: [],
  } }));
}

describe('research report integrity', () => {
  it('preserves fixed ranges, open bounds and numeric zero', () => {
    expect(formatRange({ lower: 50, upper: 100 }, ' ms')).toBe('50–100 ms');
    expect(formatRange({ lower: 60_000, upper: null }, ' ms')).toBe('60,000+ ms');
    expect(formatRange({ lower: 0, upper: 0 })).toBe('0');
    expect(formatRate({ lower: 0, upper: 0 })).toBe('0%');
  });

  it('accepts only similarly sourced and configured results for comparison', () => {
    expect(compatible(benchmark, score, { ...benchmark, pipeline: 'v2' }, score)).toBe(true);
    expect(compatible(benchmark, score, { ...benchmark, dataset_versions: ['new-data'] }, score)).toBe(false);
    expect(compatible(benchmark, score, benchmark, { ...score, k: 8 })).toBe(false);
    expect(compatible(benchmark, score, benchmark, { ...score, denominator: 100 })).toBe(false);
    expect(compatible(benchmark, score, benchmark, { ...score, split: 'calibration' })).toBe(false);
  });

  it('rejects repeated or shifted relative weeks rather than drawing overlapping trends', () => {
    expect(distinctWeeks(history(['2026-12-07', '2026-11-30', '2026-11-23', '2026-11-16']))
      ?.map(week => week.week_start_utc)).toEqual(['2026-11-16', '2026-11-23', '2026-11-30', '2026-12-07']);
    expect(distinctWeeks(history(['2026-12-07', '2026-12-07', '2026-11-23', '2026-11-16']))).toBeNull();
  });
});
