import { z } from 'zod';

export const windows = ['latest', 'previous', 'two_weeks_back', 'three_weeks_back'] as const;
export type WindowPreset = (typeof windows)[number];
export const windowLabels: Record<WindowPreset, string> = {
  latest: 'Latest sealed week', previous: 'Previous sealed week',
  two_weeks_back: 'Two weeks back', three_weeks_back: 'Three weeks back',
};

const numeric = z.number().finite().nonnegative();
const count = z.object({ lower: z.number().int().nonnegative(), upper: z.number().int().nonnegative() })
  .strict().refine(value => value.upper >= value.lower);
const range = z.object({ lower: numeric, upper: numeric.nullable() })
  .strict().refine(value => value.upper === null || value.upper >= value.lower);
const storage = z.enum(['available', 'disabled', 'empty', 'unavailable']);
const availability = z.enum(['available', 'unavailable', 'suppressed']);
const calendarDate = z.iso.date().nullable();
const volume = z.strictObject({
  metric: z.enum(['query_volume', 'index_volume', 'upload_volume']),
  unit: z.literal('operations'), status: availability, samples: count.nullable(),
});
const rate = z.strictObject({
  metric: z.enum(['query_completion', 'query_failure', 'query_cancellation', 'generation_abstention', 'initial_admission_rejection']),
  unit: z.literal('fraction'), status: availability, numerator: count.nullable(), denominator: count.nullable(),
  fraction: range.nullable(),
});
const distribution = z.strictObject({
  metric: z.enum([
    'admission_rejections', 'index_parse', 'index_chunk', 'index_embed', 'index_publish', 'index_elapsed',
    'query_embed', 'query_retrieve', 'query_context', 'query_generation', 'query_validation', 'query_first_response',
    'query_elapsed', 'provider_first_output', 'prompt_tokens', 'output_tokens', 'retrieved_evidence', 'prompt_evidence',
  ]),
  dimension: z.enum(['all', 'exact_local', 'exact_provider', 'estimated']),
  unit: z.enum(['milliseconds', 'tokens', 'chunks', 'operations']),
  status: availability, samples: count.nullable(), unavailable_samples: count.nullable(),
  bins: z.array(z.strictObject({ label: z.string().max(24), bounds: range.nullable(), count })).max(14),
  p50: range.nullable(), p95: range.nullable(),
});
const weekly = z.strictObject({
  version: z.literal(1), storage, window: z.enum(windows), week_start_utc: calendarDate,
  week_end_exclusive_utc: calendarDate, aggregation_cutoff_utc: calendarDate,
  volumes: z.array(volume).max(3), rates: z.array(rate).max(5), distributions: z.array(distribution).max(30),
});
const benchmarkMetric = z.strictObject({
  metric: z.enum([
    'precision_at_k', 'recall_at_k', 'hit_rate_at_k', 'mrr_at_k', 'ndcg_at_k', 'retrieval_latency_ms',
    'context_retention', 'citation_completeness', 'citation_validity', 'supported_claim_rate',
    'answer_correctness', 'abstention_accuracy', 'false_abstention_rate',
  ]),
  split: z.enum(['calibration', 'held_out', 'authored_protocol']), k: z.number().int().min(0).max(8),
  stratum: z.number().int().min(0).max(82), unit: z.enum(['milliseconds', 'fraction']),
  status: z.enum(['available', 'unavailable']), value: numeric.nullable(),
  denominator: z.number().int().nonnegative(), coverage: numeric.max(1).nullable(),
});
const benchmarkProfile = z.strictObject({
  profile: z.enum(['dense-r51', 'threshold-r52', 'grounding-r55']),
  dataset_versions: z.array(z.string().max(64)).max(3), pipeline: z.enum(['v1', 'v2']),
  evaluator: z.string().max(64), method: z.literal('deterministic_fixture'),
  metrics: z.array(benchmarkMetric).max(56),
});
const benchmarks = z.strictObject({
  version: z.literal(1), storage, profiles: z.array(benchmarkProfile).max(3),
});

export type Weekly = z.infer<typeof weekly>;
export type Distribution = z.infer<typeof distribution>;
export type Rate = z.infer<typeof rate>;
export type BenchmarkProfile = z.infer<typeof benchmarkProfile>;
export type BenchmarkMetric = z.infer<typeof benchmarkMetric>;
export type Range = z.infer<typeof range>;
export type Count = z.infer<typeof count>;
export type Availability = z.infer<typeof availability>;
export type AnalyticsResult<T> = { kind: 'ready'; data: T } |
  { kind: 'disabled' | 'unsupported' | 'failure' | 'loading' };

async function read<T>(path: string, schema: z.ZodType<T>, signal: AbortSignal): Promise<AnalyticsResult<T>> {
  try {
    const deadline = AbortSignal.any([signal, AbortSignal.timeout(3_000)]);
    const response = await fetch('/api/v1/research/' + path, {
      credentials: 'omit', cache: 'no-store', redirect: 'error', signal: deadline,
    });
    if (response.status === 404) return { kind: 'disabled' };
    if (!response.ok) return { kind: 'failure' };
    const payload: unknown = await response.json();
    deadline.throwIfAborted();
    if (payload && typeof payload === 'object' && 'version' in payload &&
        typeof payload.version === 'number' && payload.version !== 1) return { kind: 'unsupported' };
    const parsed = schema.safeParse(payload);
    return parsed.success ? { kind: 'ready', data: parsed.data } : { kind: 'failure' };
  } catch {
    return { kind: 'failure' };
  }
}

export async function readWeek(week: WindowPreset, signal: AbortSignal) {
  const result = await read(`weekly?week=${week}`, weekly, signal);
  return result.kind === 'ready' && result.data.window !== week ? { kind: 'failure' } as const : result;
}

export const readBenchmarks = (signal: AbortSignal) => read('benchmarks', benchmarks, signal);
