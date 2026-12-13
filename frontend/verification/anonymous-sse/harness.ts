import { consumeEventStream } from '../../src/lib/query-stream';

type Event = { type: string; [key: string]: unknown };
type Attempt = { url: string; id: string; csrf: string; mode: string; verifyTransport: boolean };

async function inspectTransport(body: ReadableStream<Uint8Array>) {
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  let eofAt = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        eofAt = performance.now();
        break;
      }
      size += value.length;
      if (size > 256 * 1024) {
        void reader.cancel().catch(() => undefined);
        throw new Error('Synthetic wire fixture exceeded its size bound.');
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.length;
  }
  const text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  const terminalCount = [...text.matchAll(/data: \{"type":"(?:complete|error|cancelled)",/g)].length;
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  const sha256 = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
  return { eof: true, size, sha256, terminalCount, eofEpochMs: performance.timeOrigin + eofAt };
}

function parseEvent(value: unknown, id: string): Event | null {
  if (!value || typeof value !== 'object') return null;
  const event = value as Event;
  if (event.request_id !== id || !['retrieval', 'generation'].includes(String(event.mode))) return null;
  if (event.type === 'start' || event.type === 'cancelled') return event;
  if (event.type === 'response' && event.result && typeof event.result === 'object') return event;
  if (event.type === 'complete' && Array.isArray(event.turn)) return event;
  if (event.type === 'error' && typeof event.code === 'string' && typeof event.message === 'string') return event;
  return null;
}

async function run(attempt: Attempt, question: string, controller: AbortController) {
  const initiated = performance.now();
  const times: Record<string, number> = { initiated: 0 };
  const events: Event[] = [];
  const elapsed = () => performance.now() - initiated;
  let status: number | null = null;
  let type: string | null = null;
  let cache: string | null = null;
  let error: string | null = null;
  let wire: Awaited<ReturnType<typeof inspectTransport>> | null = null;
  try {
    const response = await fetch(attempt.url, {
      method: 'POST',
      signal: controller.signal,
      headers: {
        'Content-Type': 'application/json',
        'X-DocMind-CSRF': attempt.csrf,
        ...(attempt.verifyTransport ? { 'X-Diag-Id': attempt.id } : {}),
      },
      body: JSON.stringify({ request_id: attempt.id, question, mode: attempt.mode }),
    });
    times.headers = elapsed();
    status = response.status;
    type = response.headers.get('content-type');
    cache = response.headers.get('cache-control');
    if (response.ok && response.body) {
      const [parser, transport] = attempt.verifyTransport ? response.body.tee() : [response.body, null];
      await Promise.all([consumeEventStream(parser, controller.signal, value => parseEvent(value, attempt.id), event => {
        if (!events.length) times.firstEvent = elapsed();
        if (['complete', 'error', 'cancelled'].includes(event.type)) times.finalEvent = elapsed();
        events.push(event);
        if (event.type === 'error') error = String(event.message);
      }), transport && inspectTransport(transport).then(value => {
        wire = value;
        times.browserEof = elapsed();
      })]);
    }
  } catch (cause) {
    error = cause instanceof Error ? cause.message : String(cause);
    if (controller.signal.aborted) times.cancellation = elapsed();
  }
  times.readerSettled = elapsed();
  return { events, status, type, cache, times, error, aborted: controller.signal.aborted, wire };
}

async function fragmented(id: string, earlyEof: boolean) {
  const utf8 = new TextEncoder();
  const start = 'data: {"type":"start","mode":"retrieval","request_id":"' + id + '"}\r\n\r\n';
  const response = 'data: {"type":"response","mode":"retrieval","request_id":"' + id
    + '",\r\ndata: "result":{"answer":"café 漢字"}}\r\n\r\n';
  const complete = 'data: {"type":"complete","mode":"retrieval","request_id":"' + id + '","turn":[]}\r\n\r\n';
  const data = utf8.encode(start + response + (earlyEof ? '' : complete));
  let next = 0;
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (next < data.length) controller.enqueue(data.subarray(next, ++next));
      else controller.close();
    },
  });
  const events: Event[] = [];
  let error: string | null = null;
  try {
    await consumeEventStream(stream, new AbortController().signal, value => parseEvent(value, id), event => events.push(event));
  } catch (cause) {
    error = cause instanceof Error ? cause.message : String(cause);
  }
  return { events, error };
}

let attempt: Attempt | null = null;
let controller: AbortController | null = null;
let result: Promise<Awaited<ReturnType<typeof run>>> | null = null;
const form = document.querySelector('form')!;
const send = form.querySelector('button')!;
const stop = document.querySelector<HTMLButtonElement>('#stop')!;
const alert = document.querySelector('[role=alert]')!;
const output = document.querySelector('[role=status]')!;

form.addEventListener('submit', event => {
  event.preventDefault();
  if (!attempt || controller) return;
  controller = new AbortController();
  send.disabled = true;
  stop.disabled = false;
  alert.textContent = '';
  output.textContent = '';
  const question = String(new FormData(form).get('question'));
  result = run(attempt, question, controller).then(outcome => {
    alert.textContent = outcome.error ?? '';
    output.textContent = outcome.events.at(-1)?.type ?? '';
    return outcome;
  }).finally(() => {
    controller = null;
    send.disabled = false;
    stop.disabled = true;
  });
});
stop.addEventListener('click', () => controller?.abort());

const restored = fetch('/api/v1/session').then(async response => ({
  status: response.status, hasCsrf: response.ok && typeof (await response.json()).csrf_token === 'string',
}));

export const verification = {
  setAttempt(value: Attempt) { attempt = value; },
  result() { return result; },
  fragmented,
  restored,
};
Object.assign(window, { verification });
