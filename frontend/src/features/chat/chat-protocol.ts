import { z } from 'zod';
import { consumeEventStream } from '../../lib/query-stream';

export const mode = z.enum(['retrieval', 'generation']);
export type ResponseMode = z.infer<typeof mode>;
export const documentId = z.string().regex(/^doc_[a-f0-9]{32}$/);
const generationStatus = z.enum(['answered', 'partial', 'conflicting', 'ambiguous', 'insufficient_evidence']);
const outcome = z.enum(['evidence', 'no_evidence']);
const positive = z.number().int().positive();
const message = z.object({
  id: z.string().regex(/^msg_[a-f0-9]{32}$/),
  role: z.enum(['user', 'assistant']),
  content: z.string().max(65_536),
  created_at: z.number().int().nonnegative(),
});
const citation = z.object({
  file: z.string().min(1).max(255), page: positive, rank: positive.nullish(),
  document_id: documentId.nullish(), excerpt: z.string().max(65_536).nullish(),
});
export const historyMessage = message.extend({
  citations: z.array(citation).max(100),
  response_mode: mode.nullish(),
  query_request_id: z.string().max(128).nullish(),
  outcome: outcome.nullish(),
  generation_status: generationStatus.nullish(),
});
export type ChatMessage = z.infer<typeof historyMessage>;
export type Citation = z.infer<typeof citation>;
export const queryScope = z.object({
  document_ids: z.array(documentId).min(1).max(16).refine(ids => new Set(ids).size === ids.length),
  revision: z.string().regex(/^[a-f0-9]{64}$/),
  generation_available: z.boolean(),
});
export type QueryScope = z.infer<typeof queryScope>;
export type QueryAttempt = { id: string; question: string; mode: ResponseMode; scope: QueryScope };

const sourceId = z.string().regex(/^S[1-4]$/);
const chunkId = z.string().min(1).max(128);
const passage = z.object({ source_id: sourceId, chunk_id: chunkId, document_id: documentId, filename: z.string().min(1).max(255),
  page: positive, text: z.string().min(1).max(2000).refine(text => [...text].length <= 1000), rank: positive.max(4) });
const streamCitation = citation.extend({ document_id: documentId, source_id: sourceId, chunk_id: chunkId });
const result = z.discriminatedUnion('mode', [
  z.object({
    mode: z.literal('retrieval'), delivery: z.literal('retrieval'), outcome,
    answer: z.null(), passages: z.array(passage).max(4), citations: z.array(streamCitation).max(4),
  }),
  z.object({
    mode: z.literal('generation'), delivery: z.literal('buffered'), outcome,
    answer: z.string().min(1).max(65_536), generation_status: generationStatus,
    passages: z.array(z.never()).length(0), citations: z.array(streamCitation).max(4),
  }),
]);
const identity = z.object({ request_id: z.string(), mode });
const event = z.discriminatedUnion('type', [
  identity.extend({ type: z.literal('start') }),
  identity.extend({ type: z.literal('heartbeat') }),
  identity.extend({ type: z.literal('delta'), content: z.string().max(65_536) }),
  identity.extend({ type: z.literal('response'), replayed: z.boolean(), result }),
  identity.extend({ type: z.literal('complete'), replayed: z.boolean(), turn: z.tuple([message, message]) }),
  identity.extend({ type: z.literal('cancelled') }),
  identity.extend({ type: z.literal('error'), code: z.string().max(64), retry_after_seconds: positive.max(86_400).optional() }),
]);

export type QueryResult =
  | { kind: 'complete'; turn: ChatMessage[]; replayed: boolean }
  | { kind: 'cancelled' }
  | { kind: 'error'; code: string; retryAfter?: number };

function invalid(): never {
  throw new Error('Invalid anonymous query response');
}

export async function readChatStream(
  body: ReadableStream<Uint8Array>, attempt: QueryAttempt, signal: AbortSignal, onStart: () => void,
): Promise<QueryResult> {
  let preview: Extract<z.infer<typeof event>, { type: 'response' }> | undefined;
  let terminal: QueryResult | undefined;
  const ids = new Set(attempt.scope.document_ids);
  await consumeEventStream(body, signal, value => {
    const decoded = event.safeParse(value);
    if (!decoded.success || decoded.data.request_id !== attempt.id || decoded.data.mode !== attempt.mode) return null;
    return decoded.data;
  }, frame => {
    switch (frame.type) {
      case 'start':
        onStart();
        break;
      case 'delta':
        // The current anonymous contract buffers and validates generation before delivery.
        // Provisional content is deliberately never assembled, stored or rendered.
        if (preview) invalid();
        break;
      case 'response': {
        const response = frame.result;
        if (preview || response.mode !== attempt.mode ||
            response.citations.some(source => !ids.has(source.document_id)) ||
            response.passages.some(source => !ids.has(source.document_id))) invalid();
        if (response.mode === 'retrieval' && (
          response.passages.length !== response.citations.length ||
          (response.outcome === 'evidence') !== (response.passages.length > 0) ||
          response.passages.some((passage, index) => {
            const source = response.citations[index];
            return source.document_id !== passage.document_id || source.file !== passage.filename ||
              source.page !== passage.page || source.rank !== passage.rank ||
              source.source_id !== passage.source_id || source.chunk_id !== passage.chunk_id;
          }))) invalid();
        if (response.mode === 'generation') {
          const abstained = ['ambiguous', 'insufficient_evidence'].includes(response.generation_status);
          if (abstained !== (response.citations.length === 0) ||
              (response.generation_status === 'conflicting' &&
                new Set(response.citations.map(source => source.source_id)).size < 2)) invalid();
        }
        preview = frame;
        break;
      }
      case 'complete': {
        const [user, assistant] = frame.turn;
        if (!preview || preview.replayed !== frame.replayed || user.role !== 'user' || assistant.role !== 'assistant' ||
            user.id === assistant.id || user.content !== attempt.question) invalid();
        const { result } = preview;
        const content = result.mode === 'generation' ? result.answer :
          result.passages.map(item => `[${item.source_id}] ${item.text}`).join('\n\n') || 'No passages retrieved.';
        if (assistant.content !== content) invalid();
        terminal = { kind: 'complete', replayed: frame.replayed, turn: [
          { ...user, citations: [] },
          { ...assistant, citations: result.citations, response_mode: result.mode, outcome: result.outcome,
            generation_status: result.mode === 'generation' ? result.generation_status : undefined,
            query_request_id: attempt.id },
        ] };
        break;
      }
      case 'cancelled':
        terminal = { kind: 'cancelled' };
        break;
      case 'error':
        terminal = { kind: 'error', code: frame.code, retryAfter: frame.retry_after_seconds };
        break;
    }
  }, { maxBytes: 256 * 1024, maxFrame: 96 * 1024 });
  return terminal ?? invalid();
}
