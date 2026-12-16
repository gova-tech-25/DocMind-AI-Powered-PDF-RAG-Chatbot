import type { StreamEvent } from '@/types';

/** Parse complete SSE frames while retaining a partial line and UTF-8 sequence. */
export function consumeQueryStream(
  body: ReadableStream<Uint8Array>,
  requestId: string,
  signal: AbortSignal,
  onEvent: (event: StreamEvent) => void,
): Promise<void> {
  return consumeEventStream(body, signal, (value) => readEvent(value, requestId), onEvent);
}

/** Share SSE framing while keeping each query endpoint's event contract separate. */
export async function consumeEventStream<Event extends { type: string }>(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  decodeEvent: (value: unknown) => Event | null,
  onEvent: (event: Event) => void,
  bounds?: { maxBytes: number; maxFrame: number },
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: Boolean(bounds) });
  let line = '';
  let skipLF = false;
  let data: string[] = [];
  let started = false;
  let terminal = false;
  let bytes = 0;
  let frame = 0;

  function invalid() {
    if (bounds) throw new Error('Invalid query stream frame');
  }

  function acceptLine() {
    const field = line;
    line = '';
    if (field === '') {
      if (!data.length) return;
      const payload = data.join('\n');
      data = [];
      frame = 0;
      let parsed: unknown;
      try {
        parsed = JSON.parse(payload);
      } catch {
        invalid();
        return;
      }
      const event = decodeEvent(parsed);
      if (!event || (event.type === 'start' && started)) {
        invalid();
        return;
      }
      if (event.type === 'heartbeat') return;
      if (event.type === 'start') started = true;
      if (!started && event.type !== 'error' && event.type !== 'cancelled') {
        invalid();
        return;
      }
      terminal = event.type === 'complete' || event.type === 'cancelled' || event.type === 'error';
      signal.throwIfAborted();
      onEvent(event);
    } else if (field === 'data' || field.startsWith('data:')) {
      const value = field.slice(5);
      frame += value.length + 1;
      if (bounds && frame > bounds.maxFrame) invalid();
      data.push(value.startsWith(' ') ? value.slice(1) : value);
    }
  }

  function acceptText(text: string) {
    // CR, LF and CRLF can all terminate a line. A CRLF pair may span reads.
    for (const ch of text) {
      if (terminal) return;
      if (skipLF) {
        skipLF = false;
        if (ch === '\n') continue;
      }
      if (ch === '\r' || ch === '\n') {
        skipLF = ch === '\r';
        acceptLine();
      } else {
        line += ch;
        if (bounds && line.length > bounds.maxFrame) invalid();
      }
    }
  }

  try {
    while (!terminal) {
      signal.throwIfAborted();
      const { done, value } = await reader.read();
      signal.throwIfAborted();
      bytes += value?.byteLength ?? 0;
      if (bounds && bytes > bounds.maxBytes) invalid();
      acceptText(decoder.decode(value, { stream: !done }));
      if (done) break;
    }
    if (!terminal) throw new Error('The response ended before a final answer arrived.');
  } finally {
    void reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

function readEvent(value: unknown, requestId: string): StreamEvent | null {
  if (typeof value !== 'object' || value === null || !('request_id' in value) || value.request_id !== requestId) return null;
  if (!('type' in value)) return null;
  switch (value.type) {
    case 'start':
      if ('mode' in value && ['native', 'buffered', 'no_evidence', 'replay'].includes(String(value.mode))) {
        return value as StreamEvent;
      }
      break;
    case 'delta':
    case 'error':
      if ('content' in value && typeof value.content === 'string') return value as StreamEvent;
      break;
    case 'cancelled':
      return value as StreamEvent;
    case 'complete':
      if ('result' in value && isFinalAnswer(value.result)) return value as StreamEvent;
      break;
  }
  return null;
}

function isFinalAnswer(result: unknown): boolean {
  if (typeof result !== 'object' || result === null) return false;
  return 'answer' in result && typeof result.answer === 'string' &&
    'message_id' in result && typeof result.message_id === 'string' &&
    'sources' in result && Array.isArray(result.sources) &&
    result.sources.every((source) => typeof source?.file === 'string' && Number.isInteger(source?.page));
}
