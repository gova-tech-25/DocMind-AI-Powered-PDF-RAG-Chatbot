import { expect, test, type BrowserContext, type Route } from '@playwright/test';

const session = '/api/v1/session';
const id = 'chat_' + 'e'.repeat(32);
const documentId = 'doc_' + 'e'.repeat(32);
const retrievalId = 'dae83944-8cdb-4f2b-8420-4342340ca4e6';
const generationId = 'c960246e-4406-4033-912c-c37030d3256e';
const chat = `/chat/${id}`;
const retrieval = { version: 1, mode: 'retrieval', status: 'complete', delivery: 'complete', embed_ms: 0,
  retrieval_ms: 4.3, end_to_end_ms: 12, first_response_ms: 10.1, evidence_retrieved: 0 };
const generation = { version: 1, mode: 'generation', status: 'complete', delivery: 'complete',
  evidence_retrieved: 4, evidence_in_prompt: 2, prompt_tokens: { count: 120, method: 'exact_local' },
  output_tokens: { count: 0, method: 'estimated' }, generation_ms: 80, validation_ms: 9,
  provider_delivery: 'native', provider_first_output_ms: 15, first_response_ms: 94, end_to_end_ms: 96 };
const saved = (index: number, mode?: 'retrieval' | 'generation', request?: string) => ({
  id: 'msg_' + String(index).padStart(32, '0'), role: 'assistant', content: 'Saved response ' + index,
  created_at: index, citations: [], response_mode: mode, query_request_id: request,
});
type MetricHandler = (route: Route, id: string) => Promise<void>;

async function fixture(context: BrowserContext) {
  const metricsCalls: string[] = [];
  const otherWrites: string[] = [];
  const history: object[] = [saved(1, 'retrieval', retrievalId), saved(2, 'generation', generationId), saved(3)];
  const state = { expired: false, handler: undefined as MetricHandler | undefined, submitted: [] as string[] };
  const expires = new Date(Date.now() + 3_600_000).toISOString();
  await context.route(/\/api\/v1\/session(?:[/?]|$)/, async route => {
    const call = route.request();
    const url = new URL(call.url());
    const path = url.pathname;
    if (call.method() !== 'GET') otherWrites.push(path);
    if (state.expired) return route.fulfill({ status: 401 });
    if (path === session) return route.fulfill({ json: { status: 'active', expires_at: expires, csrf_token: 'A'.repeat(43) } });
    if (path === `${session}/documents`) return route.fulfill({ json: [{
      id: documentId, filename: 'metrics-fixture.pdf', status: 'ready', file_size: 900,
      page_count: 1, chunk_count: 1, created_at: 1, updated_at: 1,
    }] });
    if (path.endsWith('/documents')) return route.fulfill({ json: {
      document_ids: [documentId], revision: 'a'.repeat(64), generation_available: true,
    } });
    if (path.endsWith('/messages')) return route.fulfill({ json: { items: history, next_before: null } });
    if (path.endsWith('/query/metrics')) {
      const key = call.headers()['x-docmind-query-id'];
      metricsCalls.push(key);
      expect(call.method()).toBe('GET');
      expect(url.search).toBe('');
      expect(call.headers()['x-docmind-csrf']).toBeUndefined();
      if (state.handler) return state.handler(route, key);
      return route.fulfill({ json: key === retrievalId ? retrieval : generation });
    }
    if (path.endsWith('/query/stream')) {
      const body = call.postDataJSON();
      state.submitted.push(body.request_id);
      const streamed = (events: object[]) => route.fulfill({ contentType: 'text/event-stream',
        body: events.map(event => `data: ${JSON.stringify({ request_id: body.request_id, mode: body.mode, ...event })}\n\n`).join('') });
      if (state.submitted.length === 1) return streamed([{ type: 'start' }, { type: 'cancelled' }]);
      if (state.submitted.length === 3) return streamed([{ type: 'start' }, { type: 'error', code: 'generation_invalid_answer' }]);
      const user = { id: 'msg_' + 'a'.repeat(32), role: 'user', content: body.question, created_at: 5 };
      const assistant = { id: 'msg_' + 'b'.repeat(32), role: 'assistant', content: 'No passages retrieved.', created_at: 5 };
      history.push({ ...user, citations: [] }, { ...assistant, citations: [],
        response_mode: 'retrieval', query_request_id: body.request_id, outcome: 'no_evidence' });
      return streamed([{ type: 'start' }, { type: 'response', replayed: true,
        result: { mode: 'retrieval', delivery: 'retrieval', outcome: 'no_evidence', answer: null, passages: [], citations: [] } },
      { type: 'complete', replayed: true, turn: [user, assistant] }]);
    }
    return route.fulfill({ status: 404 });
  });
  return { state, metricsCalls, otherWrites, expires };
}

test('reads each restored turn on demand and shows zero, overlap and token provenance on mobile', async ({ page, context }) => {
  const { metricsCalls, otherWrites, expires } = await fixture(context);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(chat);
  const first = page.getByRole('article').filter({ hasText: 'Saved response 1' });
  const second = page.getByRole('article').filter({ hasText: 'Saved response 2' });
  const summary = first.getByText('Query performance', { exact: true });
  await expect(summary).toBeVisible();
  expect(metricsCalls).toEqual([]);
  await summary.focus();
  await page.keyboard.press('Enter');
  await expect(first.getByText('0 ms', { exact: true })).toBeVisible();
  await expect(first.getByText('10.1 ms', { exact: true })).toBeVisible();
  await expect(first.getByText('Unavailable', { exact: true }).first()).toBeVisible();
  await expect(first.getByText(/Stages can overlap/)).toBeVisible();
  await second.getByText('Query performance', { exact: true }).click();
  await expect(second.getByText('120 · Exact, local', { exact: true })).toBeVisible();
  await expect(second.getByText('0 · Estimated', { exact: true })).toBeVisible();
  await expect(second.getByText('15 ms', { exact: true })).toBeVisible();
  await expect(second.getByText('94 ms', { exact: true })).toBeVisible();
  await expect(second.getByText('Omitted from prompt', { exact: true }).locator('..').getByText('2', { exact: true })).toBeVisible();
  await summary.click();
  await summary.click();
  expect(metricsCalls).toEqual([retrievalId, generationId]);
  await page.reload();
  await expect(summary).toBeVisible();
  expect(metricsCalls).toHaveLength(2);
  await summary.click();
  await expect(first.getByText('0 ms', { exact: true })).toBeVisible();
  expect(metricsCalls).toEqual([retrievalId, generationId, retrievalId]);
  expect(otherWrites).toEqual([]);
  await expect(page.locator('time')).toHaveAttribute('datetime', new Date(expires).toISOString());
  expect(await page.evaluate(() => [document.documentElement.scrollWidth, localStorage.length, sessionStorage.length]))
    .toEqual([390, 0, 0]);
});

test('keeps request failures, unsupported records and expired records separate from chat', async ({ page, context }) => {
  const { state, metricsCalls } = await fixture(context);
  state.handler = async (route, key) => route.fulfill({ status: key === retrievalId ? 503 : 404 });
  await page.goto(chat);
  const first = page.getByRole('article').filter({ hasText: 'Saved response 1' });
  const second = page.getByRole('article').filter({ hasText: 'Saved response 2' });
  const legacy = page.getByRole('article').filter({ hasText: 'Saved response 3' });
  await legacy.getByText('Query performance', { exact: true }).click();
  await expect(legacy.getByText(/unsupported for this response/)).toBeVisible();
  expect(metricsCalls).toEqual([]);
  await first.getByText('Query performance', { exact: true }).click();
  await expect(first.getByText('Performance measurements could not be loaded.')).toBeVisible();
  await second.getByText('Query performance', { exact: true }).click();
  await expect(second.getByText(/Temporary performance measurements are unavailable/)).toBeVisible();
  expect(metricsCalls).toEqual([retrievalId, generationId, generationId]);
  state.handler = async route => route.fulfill({ json: { ...retrieval, version: 2 } });
  await first.getByRole('button', { name: 'Check metrics again' }).click();
  await expect(first.getByText(/unsupported for this response/)).toBeVisible();
  await expect(page.getByText('Saved response 1', { exact: true })).toBeVisible();
  await expect(page.getByText('Saved response 2', { exact: true })).toBeVisible();
});

test('associates cancelled and failed attempts and reuses the original record on replay', async ({ page, context }) => {
  const { state, metricsCalls } = await fixture(context);
  state.handler = async (route, key) => route.fulfill({ json: { ...retrieval,
    status: key === state.submitted[0] ? 'cancelled' : 'failed', delivery: 'disconnect' } });
  await page.goto(chat);
  const input = page.getByRole('textbox', { name: 'Question' });
  await input.fill('A question to cancel');
  await page.getByRole('button', { name: 'Send question', exact: true }).click();
  const attempt = page.getByLabel('Most recent interrupted or failed request');
  await attempt.getByText('Query performance', { exact: true }).click();
  await expect(attempt.getByText('Cancelled', { exact: true })).toBeVisible();
  expect(metricsCalls).toEqual([state.submitted[0]]);
  await page.getByRole('button', { name: 'Retry same request' }).click();
  const replay = page.getByRole('article').filter({ hasText: 'No passages retrieved.' });
  await replay.getByText('Query performance', { exact: true }).click();
  await expect(replay.getByText('Cancelled', { exact: true })).toBeVisible();
  expect(state.submitted[1]).toBe(state.submitted[0]);
  expect(metricsCalls).toEqual([state.submitted[0]]);
  await input.fill('A different question');
  await page.getByRole('button', { name: 'Send question', exact: true }).click();
  await attempt.getByText('Query performance', { exact: true }).click();
  await expect(attempt.getByText('Failed', { exact: true })).toBeVisible();
  expect(metricsCalls).toEqual([state.submitted[0], state.submitted[2]]);
});

test('discards a delayed metrics response after confirmed expiry', async ({ page, context }) => {
  const { state, metricsCalls } = await fixture(context);
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve; });
  state.handler = async route => {
    await held;
    await route.fulfill({ json: retrieval }).catch(() => {});
  };
  await page.goto(chat);
  await page.getByRole('article').filter({ hasText: 'Saved response 1' })
    .getByText('Query performance', { exact: true }).click();
  await expect.poll(() => metricsCalls.length).toBe(1);
  await expect(page.getByText('Loading performance measurements…', { exact: true })).toBeVisible();
  state.expired = true;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(page.getByRole('heading', { name: 'Session expired' })).toBeVisible();
  release();
  await expect(page.getByText('Saved response 1', { exact: true })).toHaveCount(0);
  await expect(page.getByText('Query performance', { exact: true })).toHaveCount(0);
});
