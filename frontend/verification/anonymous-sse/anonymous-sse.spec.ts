import { expect, test, type APIResponse, type BrowserContext, type Page, type Response, type TestInfo } from '@playwright/test';
import { createHash, randomUUID } from 'node:crypto';
import type { verification } from './harness';

type VerificationHarness = typeof verification;
declare global {
  interface Window { verification: VerificationHarness; }
}

const sessions = '/api/v1/session';
const caption = 'What does the handbook say about annual leave?';
const terminals = new Set(['complete', 'error', 'cancelled']);
type BrowserOutcome = NonNullable<Awaited<ReturnType<typeof verification.result>>>;

function syntheticPdf() {
  const stream = 'BT /F1 12 Tf 10 700 Td (Synthetic annual leave policy allows ten days.) Tj ET';
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Count 1 /Kids [3 0 R] >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    '<< /Length ' + stream.length + ' >>\nstream\n' + stream + '\nendstream',
  ];
  let value = '%PDF-1.4\n';
  const offsets = objects.map((object, i) => {
    const offset = value.length;
    value += (i + 1) + ' 0 obj\n' + object + '\nendobj\n';
    return offset.toString().padStart(10, '0') + ' 00000 n \n';
  });
  const start = value.length;
  return Buffer.from(value + 'xref\n0 6\n0000000000 65535 f \n' + offsets.join('')
    + 'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n' + start + '\n%%EOF\n');
}

async function visit(page: Page) {
  expect((await page.goto('/verification-sse/'))?.ok()).toBe(true);
  await expect(page.getByRole('heading')).toHaveText('Anonymous SSE verification');
  await page.waitForFunction(() => Boolean(window.verification));
}

async function provision(operation: () => Promise<APIResponse>, busyCodes: string[]) {
  const end = Date.now() + 12_000;
  for (;;) {
    const response = await operation();
    if (![409, 503].includes(response.status())) return response;
    const detail = (await response.json()).detail;
    if (process.env.DOCMIND_REPORT_ADMISSION === '1') {
      console.log(JSON.stringify({ fixtureAdmission: response.status(), code: detail?.code,
        retryAfter: response.headers()['retry-after'] ?? null }));
    }
    if (Date.now() >= end || !busyCodes.includes(detail?.code)) return response;
    // Only setup may contend for upload/index capacity. Query attempts are never retried.
    await new Promise(resolve => setTimeout(resolve, 200));
  }
}

async function owner(page: Page, indexed = true) {
  await visit(page);
  const origin = new URL(page.url()).origin;
  const http = page.request;
  const session = await http.post(sessions, { headers: { Origin: origin } });
  expect(session.status()).toBe(201);
  const csrf: string = (await session.json()).csrf_token;
  expect(csrf).toBeTruthy();
  const cookies = await page.context().cookies();
  expect(cookies.some(cookie => cookie.httpOnly && cookie.secure)).toBe(true);
  const headers = { Origin: origin, 'X-DocMind-CSRF': csrf };
  const created = await http.post(sessions + '/conversations', { headers, data: { title: 'Synthetic SSE verification' } });
  expect(created.status()).toBe(201);
  const conversation: string = (await created.json()).id;
  const path = sessions + '/conversations/' + conversation;
  let document: string | null = null;
  if (indexed) {
    const uploaded = await provision(() => http.post(sessions + '/documents/upload', {
      headers, multipart: { file: { name: 'handbook.pdf', mimeType: 'application/pdf', buffer: syntheticPdf() } },
    }), ['upload_capacity']);
    expect(uploaded.status()).toBe(201);
    document = (await uploaded.json()).id;
    const index = await provision(() => http.post(sessions + '/documents/' + document + '/index', { headers }), ['index_capacity']);
    expect(index.status()).toBe(200);
    expect((await index.json()).status).toBe('ready');
    expect((await http.put(path + '/documents', { headers, data: { document_ids: [document] } })).status()).toBe(200);
  }
  const stripe = document === null ? null : createHash('sha256').update(document).digest()[0];
  return { csrf, headers, conversation, document, stripe, path, url: path + '/query/stream' };
}

async function setAttempt(page: Page, url: string, id: string, csrf: string, mode: string, question: string, verifyTransport = false) {
  await page.evaluate(value => window.verification.setAttempt(value), { url, id, csrf, mode, verifyTransport });
  await page.getByRole('textbox', { name: 'Question' }).fill(question);
}

async function send(page: Page, url: string, id: string, csrf: string, mode = 'retrieval', question = caption, verifyTransport = false) {
  await setAttempt(page, url, id, csrf, mode, question, verifyTransport);
  await page.getByRole('button', { name: 'Send' }).click();
}

async function result(page: Page): Promise<BrowserOutcome> {
  const outcome = await page.evaluate(() => window.verification.result());
  expect(outcome).not.toBeNull();
  return outcome!;
}

async function observe(page: Page, conversation: string, key: string, change: { expire?: boolean; release?: boolean } = {}) {
  const control = process.env.R34_CONTROL;
  if (!control) throw new Error('Missing disposable server control configuration.');
  const response = await page.request.post('/api/v1/verification/sse-state', {
    headers: { 'X-Test-Control': control }, data: { conversation, key, ...change },
  });
  expect(response.status()).toBe(200);
  return await response.json() as {
    opened: number; closed: number; stored: number; provider_lifetime_ms: number;
    asgi: { returned: boolean } | null; ingress: unknown[];
  };
}

async function watchTransport(page: Page, url: string, id: string) {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Network.enable');
  let request: { id: string; timeOrigin: number } | undefined;
  let network: { phase: string; cancelled?: boolean; epochMs: number } | undefined;
  const playwright: string[] = [];
  cdp.on('Network.requestWillBeSent', event => {
    if (!event.request.url.endsWith(url) || event.request.method !== 'POST') return;
    const headers = Object.entries(event.request.headers);
    if (!headers.some(([key, value]) => key.toLowerCase() === 'x-diag-id' && value === id)) return;
    request = { id: event.requestId, timeOrigin: event.wallTime - event.timestamp };
  });
  cdp.on('Network.loadingFinished', event => {
    if (request?.id === event.requestId) network = { phase: 'loadingFinished', epochMs: (request.timeOrigin + event.timestamp) * 1000 };
  });
  cdp.on('Network.loadingFailed', event => {
    if (request?.id === event.requestId) network = { phase: 'loadingFailed', cancelled: event.canceled, epochMs: (request.timeOrigin + event.timestamp) * 1000 };
  });
  page.on('requestfinished', event => { if (event.url().endsWith(url)) playwright.push('requestfinished'); });
  page.on('requestfailed', event => { if (event.url().endsWith(url)) playwright.push('requestfailed'); });

  return async (response: Response) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finished = await Promise.race([
      response.finished().then(value => value === null ? 'resolved' : 'error', () => 'rejected'),
      new Promise<string>(resolve => { timer = setTimeout(() => resolve('pending'), 750); }),
    ]);
    clearTimeout(timer);
    await expect.poll(() => network?.phase).toBeDefined();
    await cdp.detach();
    return { network: network!, playwright, finished };
  };
}

async function proveTransport(page: Page, testInfo: TestInfo, a: Awaited<ReturnType<typeof owner>>,
  id: string, answer: BrowserOutcome, response: Response, terminal: 'complete' | 'error',
  readDiagnostic: (response: Response) => Promise<{
    network: { phase: string; cancelled?: boolean; epochMs: number }; playwright: string[]; finished: string;
  }>) {
  const diagnostic = await readDiagnostic(response);
  expect(answer.status).toBe(200);
  expect(answer.type).toContain('text/event-stream');
  expect(answer.cache).toBe('no-store');
  expect(answer.aborted).toBe(false);
  expect(answer.wire).toMatchObject({ eof: true, terminalCount: 1 });
  const wire = answer.wire!;
  if (diagnostic.network.phase === 'loadingFailed') {
    expect(diagnostic.network.cancelled).toBe(true);
    expect(diagnostic.network.epochMs).toBeGreaterThanOrEqual(wire.eofEpochMs);
  }
  await expect.poll(async () => {
    const state = await observe(page, a.conversation, id);
    return state.asgi?.returned === true && state.ingress.length > 0;
  }).toBe(true);
  const state = await observe(page, a.conversation, id);
  expect(state).toMatchObject({
    opened: terminal === 'error' ? 1 : 0,
    closed: terminal === 'error' ? 1 : 0,
    stored: terminal === 'error' ? 0 : 2,
    asgi: {
      status: 200, returned: true, final_bodies: 1, bytes: wire.size,
      sha256: wire.sha256, terminals: [terminal], claimed_stripes: [a.stripe],
      acquisitions: 1, releases: 1,
    },
    ingress: [{ complete: 'OK', upstream: '200', status: '200' }],
  });
  await testInfo.attach('composite-transport', {
    contentType: 'application/json',
    body: JSON.stringify({ id, terminal, events: answer.events.map(event => event.type), times: answer.times, wire, diagnostic, state }),
  });
}

async function record(testInfo: TestInfo, phase: string, outcome: BrowserOutcome, finishedMs?: number) {
  await testInfo.attach(phase, {
    contentType: 'application/json',
    body: JSON.stringify({ status: outcome.status, events: outcome.events.map(event => event.type), ...outcome.times, finishedMs }),
  });
}

test('trusted browser request completes, preserves selected evidence, and restores on refresh', async ({ page }, testInfo) => {
  const a = await owner(page);
  const id = randomUUID();
  let sends = 0;
  page.on('request', req => { if (req.url().endsWith(a.url)) sends++; });
  const diagnostic = await watchTransport(page, a.url, id);
  const responseReady = page.waitForResponse(response => response.url().endsWith(a.url));
  await send(page, a.url, id, a.csrf, 'retrieval', caption, true);
  const response = await responseReady;
  const answer = await result(page);
  expect(answer.status).toBe(200);
  expect(answer.type).toContain('text/event-stream');
  expect(answer.cache).toBe('no-store');
  expect(answer.events.map(event => event.type)).toEqual(['start', 'response', 'complete']);
  expect(answer.events[1].result).toMatchObject({ mode: 'retrieval', answer: null, passages: [{ document_id: a.document }] });
  expect(answer.events[2].turn).toMatchObject([{ role: 'user' }, { role: 'assistant' }]);
  expect(sends).toBe(1);
  await proveTransport(page, testInfo, a, id, answer, response, 'complete', diagnostic);
  const metrics = await page.evaluate(async ({ path, requestId }) => {
    const reply = await fetch(path + '/query/metrics', { headers: { 'X-DocMind-Query-Id': requestId } });
    return { status: reply.status, cache: reply.headers.get('cache-control'), data: await reply.json() };
  }, { path: a.path, requestId: id });
  expect(metrics).toMatchObject({ status: 200, cache: 'no-store', data: {
    version: 1, mode: 'retrieval', status: 'complete', delivery: 'complete',
    evidence_retrieved: 1, generation_ms: null, prompt_tokens: null,
  } });
  expect(metrics.data.end_to_end_ms).toBeGreaterThanOrEqual(metrics.data.first_response_ms);
  expect(JSON.stringify(metrics.data)).not.toContain(id);
  await expect(page.getByRole('button', { name: 'Send' })).toBeEnabled();
  await page.reload();
  await page.waitForFunction(() => Boolean(window.verification));
  expect(await page.evaluate(() => window.verification.restored)).toEqual({ status: 200, hasCsrf: true });
  const history = await page.request.get(a.path + '/messages');
  expect(history.status()).toBe(200);
  expect((await history.json()).items).toHaveLength(2);
});

test('cookie, CSRF and owner checks fence query initiation', async ({ page, browser }) => {
  const a = await owner(page, false);
  const id = randomUUID();
  await send(page, a.url, id, '');
  expect(await result(page)).toMatchObject({ status: 403, events: [] });
  const other = await browser.newContext({ baseURL: new URL(page.url()).origin });
  try {
    const foreign = await other.newPage();
    await visit(foreign);
    await send(foreign, a.url, id, '');
    expect(await result(foreign)).toMatchObject({ status: 401, events: [] });
    const b = await owner(foreign, false);
    await send(foreign, a.url, id, a.csrf);
    expect(await result(foreign)).toMatchObject({ status: 403, events: [] });
    await send(foreign, a.url, id, b.csrf);
    const refused = await result(foreign);
    expect(refused.events.at(-1)).toMatchObject({ type: 'error', code: 'resource_not_found' });
    expect((await observe(page, a.conversation, id)).stored).toBe(0);
  } finally { await other.close(); }
});

test('one accepted provider error completes without resend or persistent turn', async ({ page }, testInfo) => {
  const a = await owner(page);
  const id = randomUUID();
  let sends = 0;
  page.on('request', req => { if (req.url().endsWith(a.url)) sends++; });
  const diagnostic = await watchTransport(page, a.url, id);
  const completed = page.waitForResponse(response => response.url().endsWith(a.url));
  await send(page, a.url, id, a.csrf, 'generation', caption + ' fixture-fail-' + id, true);
  const response = await completed;
  const answer = await result(page);
  await expect(page.getByRole('alert')).toHaveText('Generation did not complete.');
  await expect(page.getByRole('button', { name: 'Send' })).toBeEnabled();
  expect(answer.events.map(event => event.type)).toEqual(['start', 'error']);
  expect(sends).toBe(1);
  expect(answer.events[1]).toMatchObject({ type: 'error', code: 'generation_unavailable', message: 'Generation did not complete.' });
  expect(await observe(page, a.conversation, id)).toMatchObject({ opened: 1, closed: 1, stored: 0 });
  await proveTransport(page, testInfo, a, id, answer, response, 'error', diagnostic);
});

test('invalid citations are rejected and an explicit abstention can complete', async ({ page }) => {
  const a = await owner(page);
  const invalid = randomUUID();
  await send(page, a.url, invalid, a.csrf, 'generation', caption + ' fixture-fabricated-' + invalid);
  const rejected = await result(page);
  expect(rejected.events.map(event => event.type)).toEqual(['start', 'error']);
  expect(rejected.events[1]).toMatchObject({ type: 'error', code: 'generation_invalid_answer' });
  expect(JSON.stringify(rejected.events)).not.toContain('S99');
  expect((await observe(page, a.conversation, invalid)).stored).toBe(0);

  await expect(page.getByRole('button', { name: 'Send' })).toBeEnabled();
  const abstained = randomUUID();
  await send(page, a.url, abstained, a.csrf, 'generation', caption + ' fixture-abstain-' + abstained);
  const accepted = await result(page);
  expect(accepted.events.map(event => event.type)).toEqual(['start', 'response', 'complete']);
  expect(accepted.events[1].result).toMatchObject({ generation_status: 'insufficient_evidence', citations: [] });
  expect((await observe(page, a.conversation, abstained)).stored).toBe(2);
});

test('the production frame reader handles fragmented UTF-8, multiline data and premature EOF', async ({ page }) => {
  await visit(page);
  const decoded = await page.evaluate(id => window.verification.fragmented(id, false), randomUUID());
  expect(decoded.events.map(event => event.type)).toEqual(['start', 'response', 'complete']);
  expect(decoded.events[1].result).toEqual({ answer: 'café 漢字' });
  expect(decoded.error).toBeNull();
  const cut = await page.evaluate(id => window.verification.fragmented(id, true), randomUUID());
  expect(cut.events.map(event => event.type)).toEqual(['start', 'response']);
  expect(cut.error).toBe('The response ended before a final answer arrived.');
});

test('AbortController stops a real accepted stream and joins its provider', async ({ page }, testInfo) => {
  const a = await owner(page);
  const id = randomUUID();
  const failed = page.waitForEvent('requestfailed', req => req.url().endsWith(a.url));
  await send(page, a.url, id, a.csrf, 'generation', caption + ' fixture-hold-' + id);
  await expect.poll(async () => (await observe(page, a.conversation, id)).opened).toBe(1);
  await page.getByRole('button', { name: 'Stop' }).click();
  await failed;
  const answer = await result(page);
  expect(answer.aborted).toBe(true);
  expect(answer.events.map(event => event.type)).toEqual(['start']);
  await expect.poll(async () => await observe(page, a.conversation, id)).toMatchObject({ closed: 1, stored: 0 });
  await expect(page.getByRole('button', { name: 'Send' })).toBeEnabled();
  await record(testInfo, 'trusted-browser-abort', answer);
});

test('closing the tab disconnects the real browser transport without a partial turn', async ({ page, context }) => {
  const a = await owner(page);
  const id = randomUUID();
  await send(page, a.url, id, a.csrf, 'generation', caption + ' fixture-hold-' + id);
  await expect.poll(async () => (await observe(page, a.conversation, id)).opened).toBe(1);
  const monitor = await context.newPage();
  await page.close();
  await expect.poll(async () => await observe(monitor, a.conversation, id)).toMatchObject({ closed: 1, stored: 0 });
});

async function duplicate(context: BrowserContext, a: Awaited<ReturnType<typeof owner>>, id: string, question: string) {
  const page = await context.newPage();
  try {
    await visit(page);
    await send(page, a.url, id, a.csrf, 'generation', question);
    return await result(page);
  } finally { await page.close(); }
}

test('overlap isolates owners and prevents duplicate completion and persistence', async ({ page, browser }, testInfo) => {
  const a = await owner(page);
  const id = randomUUID();
  const question = caption + ' fixture-hold-' + id;
  const other = await browser.newContext({ baseURL: new URL(page.url()).origin });
  try {
    const foreign = await other.newPage();
    const b = await owner(foreign);
    expect(a.stripe).not.toBeNull();
    expect(b.stripe).not.toBeNull();
    expect(a.stripe).not.toBe(b.stripe);
    const otherId = randomUUID();
    await Promise.all([
      send(page, a.url, id, a.csrf, 'generation', question),
      send(foreign, b.url, otherId, b.csrf, 'generation', caption + ' fixture-hold-' + otherId),
    ]);
    await expect.poll(async () => [
      (await observe(page, a.conversation, id)).opened,
      (await observe(foreign, b.conversation, otherId)).opened,
    ]).toEqual([1, 1]);
    expect(await duplicate(page.context(), a, id, question)).toMatchObject({
      events: [{ type: 'error', code: 'query_in_flight' }],
    });
    await Promise.all([
      observe(page, a.conversation, id, { release: true }),
      observe(foreign, b.conversation, otherId, { release: true }),
    ]);
    const outcomes = await Promise.all([result(page), result(foreign)]);
    for (const [i, answer] of outcomes.entries()) {
      expect(answer.events.map(event => event.type)).toEqual(['start', 'response', 'complete']);
      expect(answer.events[1].result).toMatchObject({ citations: [{ document_id: i === 0 ? a.document : b.document }] });
      await record(testInfo, 'trusted-overlap-' + i, answer);
    }
    const replay = await duplicate(page.context(), a, id, question);
    expect(replay.events[2]).toMatchObject({ type: 'complete', replayed: true, turn: outcomes[0].events[2].turn });
    expect((await duplicate(page.context(), a, id, 'Different question')).events.at(-1)).toMatchObject({
      type: 'error', code: 'request_conflict',
    });
    expect(await observe(page, a.conversation, id)).toMatchObject({ opened: 1, closed: 1, stored: 2 });
  } finally { await other.close(); }
});

test('expired sessions fail before accepting a stream', async ({ page }) => {
  const a = await owner(page, false);
  const id = randomUUID();
  await observe(page, a.conversation, id, { expire: true });
  await send(page, a.url, id, a.csrf);
  expect(await result(page)).toMatchObject({ status: 401, events: [] });
  expect(await observe(page, a.conversation, id)).toMatchObject({ opened: 0, stored: 0 });
});

test('explicit revocation closes the provider and fences late persistence', async ({ page }) => {
  const a = await owner(page);
  const id = randomUUID();
  await send(page, a.url, id, a.csrf, 'generation', caption + ' fixture-hold-' + id);
  await expect.poll(async () => (await observe(page, a.conversation, id)).opened).toBe(1);
  expect((await page.request.delete(sessions, { headers: a.headers })).status()).toBe(204);
  const answer = await result(page);
  expect(answer.events.filter(event => terminals.has(event.type))).toHaveLength(1);
  expect(answer.events.at(-1)?.type).not.toBe('complete');
  await expect.poll(async () => await observe(page, a.conversation, id)).toMatchObject({ closed: 1, stored: 0 });
  await send(page, a.url, id, a.csrf);
  expect(await result(page)).toMatchObject({ status: 401, events: [] });
});
