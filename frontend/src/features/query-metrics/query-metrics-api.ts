import { z } from 'zod';
import { chatId, type ResourceScope } from '../documents/document-api';
import { mode, type ResponseMode } from '../chat/chat-protocol';

const queryId = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
const measurement = z.number().finite().nonnegative();
const evidence = z.number().int().min(0).max(4).nullish();
const tokens = z.object({
  count: z.number().int().min(0).max(262_144),
  method: z.enum(['estimated', 'exact_local', 'exact_provider']),
});
const contract = z.object({
  version: z.literal(1),
  mode,
  status: z.enum(['complete', 'cancelled', 'failed', 'rejected']),
  delivery: z.enum(['complete', 'disconnect', 'send_failure']).nullish(),
  answer_status: z.enum(['answered', 'partial', 'conflicting', 'ambiguous', 'insufficient_evidence']).nullish(),
  embed_ms: measurement.nullish(),
  retrieval_ms: measurement.nullish(),
  context_ms: measurement.nullish(),
  generation_ms: measurement.nullish(),
  validation_ms: measurement.nullish(),
  provider_first_output_ms: measurement.nullish(),
  provider_delivery: z.enum(['native', 'buffered']).nullish(),
  first_response_ms: measurement.nullish(),
  end_to_end_ms: measurement,
  evidence_retrieved: evidence,
  evidence_in_prompt: evidence,
  prompt_tokens: tokens.nullish(),
  output_tokens: tokens.nullish(),
}).refine(value => value.evidence_retrieved == null || value.evidence_in_prompt == null ||
  value.evidence_in_prompt <= value.evidence_retrieved);

export type QueryMetrics = z.infer<typeof contract>;
export type MetricsTarget = { id: string; mode: ResponseMode };
export type MetricsResult = { kind: 'ready'; metrics: QueryMetrics } |
  { kind: 'unavailable' | 'unsupported' | 'error' };

export function metricsTarget(id: string | null | undefined, mode: ResponseMode | null | undefined): MetricsTarget | undefined {
  return id && mode && queryId.test(id) ? { id: id.toLowerCase(), mode } : undefined;
}

function waitBriefly(signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted();
    const abort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort);
      resolve();
    }, 350);
    signal.addEventListener('abort', abort, { once: true });
  });
}

export function createMetricsReader(conversation: string, scope: ResourceScope) {
  const path = `/api/v1/session/conversations/${chatId.parse(conversation)}/query/metrics`;

  return async function read(target: MetricsTarget, signal: AbortSignal): Promise<MetricsResult> {
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        signal.throwIfAborted();
        if (!scope.current()) return { kind: 'unavailable' };
        const bounded = AbortSignal.any([signal, AbortSignal.timeout(5_000)]);
        const response = await fetch(path, {
          signal: bounded, credentials: 'same-origin', cache: 'no-store', redirect: 'error',
          headers: { 'X-DocMind-Query-Id': target.id },
        });
        bounded.throwIfAborted();
        if (!scope.current()) return { kind: 'unavailable' };
        if (!response.ok) {
          await response.body?.cancel().catch(() => undefined);
          if (response.status === 401) {
            scope.invalidate();
            return { kind: 'unavailable' };
          }
          if (response.status === 404) {
            if (attempt === 0) {
              await waitBriefly(signal);
              continue;
            }
            return { kind: 'unavailable' };
          }
          return { kind: 'error' };
        }
        const payload: unknown = await response.json();
        bounded.throwIfAborted();
        if (!scope.current()) return { kind: 'unavailable' };
        if (typeof payload === 'object' && payload !== null && 'version' in payload &&
            typeof payload.version === 'number' && payload.version !== 1) return { kind: 'unsupported' };
        const parsed = contract.safeParse(payload);
        return parsed.success && parsed.data.mode === target.mode
          ? { kind: 'ready', metrics: parsed.data } : { kind: 'error' };
      } catch {
        return { kind: 'error' };
      }
    }
    return { kind: 'unavailable' };
  };
}
