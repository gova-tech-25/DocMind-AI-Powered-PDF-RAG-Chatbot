import { describe, expect, it } from 'vitest';
import { readChatStream, type QueryAttempt } from './chat-protocol';

const id = 'doc_' + 'a'.repeat(32);
const attempt: QueryAttempt = {
  id: '149954cf-039f-450e-bb3b-841bc09b30ff', question: 'Where is the café?', mode: 'retrieval',
  scope: { document_ids: [id], revision: 'a'.repeat(64), generation_available: false },
};
const source = { source_id: 'S1', chunk_id: 'chunk1', document_id: id, page: 1, rank: 1 };
const result = {
  mode: 'retrieval', delivery: 'retrieval', outcome: 'evidence', answer: null,
  passages: [{ ...source, filename: 'a.pdf', text: 'The café is on the first floor.' }],
  citations: [{ ...source, file: 'a.pdf', excerpt: 'The café is on the first floor.' }],
};
const turn = [
  { id: 'msg_' + 'a'.repeat(32), role: 'user', content: attempt.question, created_at: 1 },
  { id: 'msg_' + 'b'.repeat(32), role: 'assistant', content: '[S1] The café is on the first floor.', created_at: 1 },
];
const start = { type: 'start' };
const preview = { type: 'response', replayed: false, result };
const complete = { type: 'complete', replayed: false, turn };
const frame = (value: object) => `data: ${JSON.stringify({ request_id: attempt.id, mode: attempt.mode, ...value })}\r\n\r\n`;

async function decode(text: string, width = 100_000) {
  const bytes = new TextEncoder().encode(text);
  let next = 0;
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (next >= bytes.length) controller.close();
      else { controller.enqueue(bytes.subarray(next, next + width)); next += width; }
    },
  });
  return readChatStream(stream, attempt, new AbortController().signal, () => {});
}

describe('anonymous query stream', () => {
  it.each([1, 100_000])('decodes fragmented UTF-8, comments and multiple events at a chunk width of %i', async width => {
    const received = await decode([frame(start), ': ping\r\n\r\n', frame({ type: 'heartbeat' }),
      frame({ type: 'delta', content: 'unvalidated token' }), frame(preview), frame(complete)].join(''), width);
    expect(received).toMatchObject({ kind: 'complete', turn: [turn[0], { ...turn[1], citations: result.citations }] });
    expect(JSON.stringify(received)).not.toContain('unvalidated token');
  });

  it('treats EOF after response as ambiguous', async () => {
    await expect(decode(frame(start) + frame(preview))).rejects.toThrow(/ended before/);
  });

  it('keeps an explicit no-evidence result distinct from a failed request', async () => {
    const noEvidence = { ...preview, result: { ...result, outcome: 'no_evidence', passages: [], citations: [] } };
    const saved = { ...complete, turn: [turn[0], { ...turn[1], content: 'No passages retrieved.' }] };
    expect(await decode(frame(start) + frame(noEvidence) + frame(saved))).toMatchObject({
      kind: 'complete', turn: [turn[0], { content: 'No passages retrieved.', outcome: 'no_evidence', citations: [] }],
    });
  });

  it.each([
    frame(preview) + frame(complete),
    frame(start) + frame(start) + frame(preview) + frame(complete),
    frame(start) + frame({ type: 'unsupported' }) + frame(preview) + frame(complete),
    frame(start) + 'data: {not-json}\n\n' + frame(preview) + frame(complete),
    frame(start) + frame({ ...preview, request_id: 'wrong-request' }) + frame(complete),
    frame(start) + frame({ ...preview, mode: 'generation' }) + frame(complete),
    frame(start) + frame(complete),
    frame(start) + frame(preview) + frame({ ...complete, replayed: true }),
  ])('rejects invalid sequence or metadata %#', async stream => {
    await expect(decode(stream)).rejects.toThrow();
  });

  it('rejects foreign citations and inconsistent page metadata', async () => {
    for (const override of [{ page: 2 }, { document_id: 'doc_' + 'b'.repeat(32) }]) {
      await expect(decode(frame(start) + frame({ ...preview,
        result: { ...result, citations: [{ ...result.citations[0], ...override }] } }) + frame(complete))).rejects.toThrow();
    }
  });

  it('reports explicit cancellation and pre-stream errors without an assistant turn', async () => {
    expect(await decode(frame(start) + frame({ type: 'cancelled' }))).toEqual({ kind: 'cancelled' });
    expect(await decode(frame({ type: 'error', code: 'query_capacity', message: 'private text',
      retry_after_seconds: 2 }))).toEqual({ kind: 'error', code: 'query_capacity', retryAfter: 2 });
  });

  it('bounds oversized frames', async () => {
    await expect(decode(frame(start) + ': ' + 'x'.repeat(100_000) + '\n\n')).rejects.toThrow(/Invalid/);
  });
});
