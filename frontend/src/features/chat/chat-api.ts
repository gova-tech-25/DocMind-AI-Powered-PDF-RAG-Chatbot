import { z } from 'zod';
import { chatId, type ResourceScope } from '../documents/document-api';
import { historyMessage, queryScope, readChatStream, type QueryAttempt } from './chat-protocol';

export class ChatFailure extends Error {
  constructor(readonly code: string, readonly status = 0, readonly retryAfter?: number) {
    super('The conversation request failed');
  }
}

const errorBody = z.object({ detail: z.object({ code: z.string().max(64) }) });
const history = z.object({
  items: z.array(historyMessage).max(20),
  next_before: z.number().int().positive().nullable(),
});

export function createChatApi(scope: ResourceScope, conversation: string) {
  const root = `/api/v1/session/conversations/${chatId.parse(conversation)}`;
  async function fetchOwned(path: string, signal: AbortSignal, timeout: number, attempt?: QueryAttempt) {
    signal.throwIfAborted();
    if (!scope.current()) throw new ChatFailure('session_changed');
    const bounded = AbortSignal.any([signal, AbortSignal.timeout(timeout)]);
    const response = await fetch(root + path, {
      method: attempt ? 'POST' : 'GET',
      credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: bounded,
      headers: attempt ? { ...scope.writeHeaders(), 'Content-Type': 'application/json', Accept: 'text/event-stream' } : undefined,
      body: attempt ? JSON.stringify({ question: attempt.question, mode: attempt.mode, request_id: attempt.id,
        expected_scope: attempt.scope.revision }) : undefined,
    });
    bounded.throwIfAborted();
    if (!scope.current()) throw new ChatFailure('session_changed');
    if (!response.ok) {
      if (response.status === 401) scope.invalidate();
      const parsed = errorBody.safeParse(await response.json().catch(() => null));
      const retry = response.headers.get('Retry-After');
      throw new ChatFailure(parsed.success ? parsed.data.detail.code : 'http_error', response.status,
        retry && /^\d{1,5}$/.test(retry) ? Number(retry) : undefined);
    }
    return { response, bounded };
  }

  async function json<T>(path: string, schema: z.ZodType<T>, signal: AbortSignal) {
    const { response } = await fetchOwned(path, signal, 10_000);
    const parsed = schema.safeParse(await response.json().catch(() => null));
    if (!parsed.success) throw new ChatFailure('invalid_response');
    signal.throwIfAborted();
    return parsed.data;
  }

  return {
    async preflight(signal: AbortSignal) {
      try {
        return await json('/documents?for_query=true', queryScope, signal);
      } catch (error) {
        if (error instanceof ChatFailure && error.status === 400 && error.code === 'session_request') {
          throw new ChatFailure('query_scope_unavailable', 404);
        }
        throw error;
      }
    },
    history: (signal: AbortSignal, before?: number) =>
      json(`/messages?latest=true&limit=20${before ? `&before=${before}` : ''}`, history, signal),
    async stream(attempt: QueryAttempt, signal: AbortSignal, onStart: () => void) {
      const { response, bounded } = await fetchOwned('/query/stream', signal, 150_000, attempt);
      if (!response.body || response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase() !== 'text/event-stream') {
        await response.body?.cancel().catch(() => undefined);
        throw new ChatFailure('invalid_stream');
      }
      return readChatStream(response.body, attempt, bounded, onStart);
    },
  };
}

const scopeErrors = new Set([
  'empty_selection', 'selection_unavailable', 'selection_changed', 'selection_limit', 'index_missing', 'index_unavailable',
]);

export function needsScopeReview(error: unknown) {
  return error instanceof ChatFailure && scopeErrors.has(error.code);
}

export function explainChatFailure(error: unknown) {
  if (needsScopeReview(error)) return 'The selected scope is unavailable or has changed. Review the PDFs before sending again.';
  if (error instanceof ChatFailure) {
    if (error.status === 404) return 'This conversation or query capability is unavailable.';
    if (error.retryAfter !== undefined) return `The service is busy. Try again in ${error.retryAfter} seconds.`;
    switch (error.code) {
      case 'query_in_flight': return 'This request is still running. Check conversation history or retry the same request.';
      case 'request_conflict': return 'This request no longer matches the original inputs and cannot be replayed.';
      case 'generation_disabled':
      case 'generation_unconfigured': return 'Validated generation is unavailable. Retrieval-only is still available when enabled.';
      case 'generation_invalid_answer': return 'The generated response failed citation or evidence validation.';
      case 'query_context_limit':
      case 'evidence_context_limit': return 'The question or selected evidence exceeds the generation context budget.';
      case 'generation_unavailable':
      case 'generation_timeout':
      case 'generation_output_limit': return 'Generation could not finish. You can retry the original request or send a new question.';
    }
    if (error.status === 403) return 'The request was not authorized. Check the session before trying again.';
    if (error.status === 503 || error.status === 429) return 'The service is temporarily busy. Check the conversation before trying again.';
  }
  return 'Delivery could not be confirmed. Check the conversation or retry the same request.';
}
