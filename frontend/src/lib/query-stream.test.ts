import { describe, expect, it } from 'vitest';
import { consumeEventStream } from './query-stream';

type Frame = { type: string; result?: { generation_status: string; answer: string; citations: unknown[] }; code?: string };

const encode = new TextEncoder();
const frame = (value: Frame) => `data: ${JSON.stringify(value)}\r\n\r\n`;
const decode = (value: unknown): Frame | null =>
  value && typeof value === 'object' && 'type' in value && typeof value.type === 'string' ? value as Frame : null;

function stream(text: string, size = 1) {
  const bytes = encode.encode(text);
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (let i = 0; i < bytes.length; i += size) controller.enqueue(bytes.slice(i, i + size));
      controller.close();
    },
  });
}

describe('anonymous query SSE framing', () => {
  it('preserves a buffered response across UTF-8, CRLF and multi-line data boundaries', async () => {
    const seen: Frame[] = [];
    const payload: Frame = { type: 'response', result: { generation_status: 'partial', answer: '“Café” [S1]', citations: [{ page: 7 }] } };
    const body = stream(frame({ type: 'start' }) +
      `data: {"type":"response",\r\ndata: "result":${JSON.stringify(payload.result)}}\r\n\r\n` + frame({ type: 'complete' }));
    await consumeEventStream(body, new AbortController().signal, decode, event => seen.push(event));
    expect(seen).toEqual([{ type: 'start' }, payload, { type: 'complete' }]);
  });

  it('terminates on invalid-answer errors and never forwards later content', async () => {
    const seen: Frame[] = [];
    const error = { type: 'error', code: 'generation_invalid_answer' };
    await consumeEventStream(stream(frame({ type: 'start' }) + frame(error) + frame({ type: 'complete' }), 9),
      new AbortController().signal, decode, event => seen.push(event));
    expect(seen).toEqual([{ type: 'start' }, error]);
  });

  it('distinguishes explicit abstention from premature EOF', async () => {
    const seen: Frame[] = [];
    const abstention = { type: 'response', result: { generation_status: 'insufficient_evidence', answer: 'Insufficient evidence.', citations: [] } };
    const began = frame({ type: 'start' }) + frame(abstention);
    await expect(consumeEventStream(stream(began, 17), new AbortController().signal, decode, event => seen.push(event)))
      .rejects.toThrow('before a final answer');
    await expect(consumeEventStream(stream(began + frame({ type: 'complete' }), 17),
      new AbortController().signal, decode, () => {})).resolves.toBeUndefined();
  });

  it('surfaces cancellation and releases the response reader', async () => {
    const controller = new AbortController();
    const body = stream(frame({ type: 'start' }) + frame({ type: 'complete' }), 9);
    const seen: Frame[] = [];
    await expect(consumeEventStream(body, controller.signal, decode, event => {
      seen.push(event);
      controller.abort();
    })).rejects.toMatchObject({ name: 'AbortError' });
    expect(seen).toEqual([{ type: 'start' }]);
    expect(body.locked).toBe(false);
  });
});
