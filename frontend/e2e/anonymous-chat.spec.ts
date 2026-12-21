import { expect, test, type BrowserContext, type Route } from '@playwright/test';

const base = '/api/v1/session';
const chat = 'chat_' + 'c'.repeat(32);
const document = 'doc_' + 'd'.repeat(32);
const root = `/chat/${chat}`;
const syntheticText = '<img src=x onerror=alert(1)> Evidence on page 2.';
const firstSource = { source_id: 'S1', chunk_id: 'one', document_id: document, page: 2, rank: 1 };
const citation = { ...firstSource, file: 'fixture.pdf', excerpt: syntheticText };
const retrieved = { mode: 'retrieval', delivery: 'retrieval', outcome: 'evidence', answer: null,
  passages: [{ ...firstSource, filename: 'fixture.pdf', text: syntheticText }], citations: [citation] };

type Submitted = { request_id: string; question: string; mode: string; expected_scope: string };
type FixtureReply = (route: Route, input: Submitted) => Promise<void>;
type History = { id: string; role: string; content: string; created_at: number; citations?: object[]; [key: string]: unknown };

function frames(input: Submitted, content: object[]) {
  return content.map(data => `data: ${JSON.stringify({ request_id: input.request_id, mode: input.mode, ...data })}\n\n`).join('');
}

async function mock(context: BrowserContext) {
  const requests: Submitted[] = [];
  const state = {
    revision: '1'.repeat(64), expired: false, selected: [document], history: [] as History[],
    disabled: false, visible: true, reply: undefined as FixtureReply | undefined,
  };
  const restore = { status: 'active', expires_at: new Date(Date.now() + 3_600_000).toISOString(), csrf_token: 'A'.repeat(43) };
  const finish = async (route: Route, input: Submitted, result = retrieved as object, answer = `[S1] ${syntheticText}`, replayed = false) => {
    const index = 1 + state.history.length;
    const turn = [
      { id: 'msg_' + String(index).padStart(32, '0'), role: 'user', content: input.question, created_at: index },
      { id: 'msg_' + String(index + 1).padStart(32, '0'), role: 'assistant', content: answer, created_at: index + 1 },
    ];
    const details = result as { generation_status?: string; citations: object[] };
    state.history.push({ ...turn[0], citations: [] }, { ...turn[1], citations: details.citations,
      response_mode: input.mode, outcome: 'evidence', generation_status: details.generation_status, query_request_id: input.request_id });
    await route.fulfill({ contentType: 'text/event-stream', body: frames(input, [
      { type: 'start' }, { type: 'response', result, replayed }, { type: 'complete', turn, replayed },
    ]) });
  };

  await context.route(/\/api\/v1\/session(?:[/?]|$)/, async route => {
    const call = route.request();
    const url = new URL(call.url());
    const path = url.pathname;
    if (state.expired) return route.fulfill({ status: 401 });
    if (path === base) return route.fulfill({ json: restore });
    if (path === base + '/documents') return route.fulfill({ json: state.visible ? [{
      id: document, filename: 'fixture.pdf', status: 'ready', file_size: 2000,
      page_count: 2, chunk_count: 2, created_at: 1, updated_at: 2,
    }] : [] });
    if (path.endsWith('/messages')) return route.fulfill({ json: { items: state.history, next_after: null, next_before: null } });
    if (path.endsWith('/documents')) {
      if (url.searchParams.has('for_query')) {
        if (state.disabled) return route.fulfill({ status: 409, json: { detail: { code: 'selection_unavailable' } } });
        return route.fulfill({ json: { document_ids: state.selected, revision: state.revision, generation_available: true } });
      }
      return route.fulfill({ json: { document_ids: state.selected } });
    }
    if (path.endsWith('/query/stream')) {
      expect(call.headers()['x-docmind-csrf']).toBe(restore.csrf_token);
      const input = call.postDataJSON() as Submitted;
      requests.push(input);
      if (state.reply) return state.reply(route, input);
      return finish(route, input);
    }
    return route.fulfill({ status: 404 });
  });
  return { state, requests, finish };
}

test('renders retrieval safely, restores the saved turn, and navigates from its authorized source', async ({ page, context }) => {
  const { requests, state } = await mock(context);
  await page.goto(root);
  const input = page.getByRole('textbox', { name: 'Question' });
  await input.fill('Where is the supporting evidence?');
  await expect(page.getByRole('button', { name: 'Send question', exact: true })).toBeEnabled();
  await input.press('Control+Enter');
  await expect(page.getByRole('article', { name: 'Retrieved evidence' })).toHaveCount(1);
  await expect(page.locator('.dm-chat-log img')).toHaveCount(0);
  const source = page.getByText('fixture.pdf · Page 2', { exact: true });
  await source.click();
  await expect(page.getByText(syntheticText, { exact: true })).toBeVisible();
  expect(requests).toHaveLength(1);
  expect(requests[0].expected_scope).toBe('1'.repeat(64));
  await page.reload();
  await expect(page.getByRole('article', { name: 'Retrieved evidence' })).toHaveCount(1);
  await source.click();
  await expect(page.getByRole('link', { name: 'Download PDF' })).toHaveAttribute('href', base + '/documents/' + document + '/content');
  await page.getByRole('link', { name: 'View document', exact: true }).click();
  await expect(page.locator('#' + document)).toBeFocused();
  state.visible = false;
  state.selected = [];
  await page.goto(root);
  await source.click();
  await expect(page.getByText('The original PDF is unavailable in this workspace.')).toBeVisible();
  await expect(page.getByText(syntheticText, { exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Download PDF' })).toHaveCount(0);
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});

test('blocks an empty or incompatible scope and requires review after a revision changes', async ({ page, context }) => {
  const { state, requests } = await mock(context);
  state.selected = [];
  await page.goto(root);
  await expect(page.getByText('No PDFs selected.').last()).toBeVisible();
  await page.getByRole('textbox', { name: 'Question' }).fill('Check the scoped PDFs.');
  await expect(page.getByRole('button', { name: 'Send question', exact: true })).toBeDisabled();
  state.selected = [document];
  state.disabled = true;
  await page.reload();
  await expect(page.getByText(/selected scope is unavailable/).first()).toBeVisible();
  state.disabled = false;
  await page.getByRole('button', { name: 'Confirm query scope' }).click();
  await page.getByRole('textbox', { name: 'Question' }).fill('Check the scoped PDFs.');
  await expect(page.getByRole('button', { name: 'Send question', exact: true })).toBeEnabled();
  state.revision = '2'.repeat(64);
  await page.getByRole('button', { name: 'Send question', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Confirm query scope' })).toBeVisible();
  expect(requests).toEqual([]);
  await page.getByRole('button', { name: 'Confirm query scope' }).click();
  await page.getByRole('button', { name: 'Send question', exact: true }).click();
  await expect.poll(() => requests[0]?.expected_scope).toBe('2'.repeat(64));
});

test('holds an early EOF preview uncommitted and retries with the identical request ID', async ({ page, context }) => {
  const { state, requests, finish } = await mock(context);
  state.reply = async (route, input) => {
    if (requests.length > 1) return finish(route, input, retrieved, `[S1] ${syntheticText}`, true);
    await route.fulfill({ contentType: 'text/event-stream', body: frames(input, [
      { type: 'start' }, { type: 'response', result: retrieved, replayed: false },
    ]) });
  };
  await page.goto(root);
  await page.getByRole('textbox', { name: 'Question' }).fill('Recover the interrupted question.');
  await page.getByRole('button', { name: 'Send question', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Retry same request' })).toBeEnabled();
  await expect(page.getByRole('article', { name: 'Retrieved evidence' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Retry same request' }).click();
  await expect(page.getByRole('article', { name: 'Retrieved evidence' })).toHaveCount(1);
  expect(requests).toHaveLength(2);
  expect(requests[1]).toEqual(requests[0]);
  state.reply = async (route, input) => {
    state.history.push(
      { id: 'msg_' + 'e'.repeat(32), role: 'user', content: input.question, created_at: 4, citations: [] },
      { id: 'msg_' + 'f'.repeat(32), role: 'assistant', content: 'Recovered saved response.',
        created_at: 4, citations: [], response_mode: 'retrieval', query_request_id: input.request_id },
    );
    await route.fulfill({ contentType: 'text/event-stream', body: frames(input, [
      { type: 'start' }, { type: 'response', result: retrieved, replayed: false },
    ]) });
  };
  await page.getByRole('textbox', { name: 'Question' }).fill('A second question with lost delivery.');
  await page.getByRole('button', { name: 'Send question', exact: true }).click();
  await expect(page.getByText('Recovered saved response.', { exact: true })).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Question' })).toHaveValue('');
});

test('renders validated generation states and keeps fabricated terminal failures out of history', async ({ page, context }) => {
  const { state, finish } = await mock(context);
  state.reply = async (route, input) => {
    const variants = ['partial', 'conflicting', 'ambiguous', 'insufficient_evidence'];
    const generation_status = variants.find(name => input.question.includes(name));
    if (!generation_status) return route.fulfill({ contentType: 'text/event-stream', body: frames(input, [
      { type: 'start' }, { type: 'delta', content: 'provisional secret' },
      { type: 'error', code: 'generation_invalid_answer', message: '<b>fabricated</b>' },
    ]) });
    const answer = `Validated ${generation_status} response.`;
    const citations = generation_status === 'conflicting' ? [citation, { ...citation, source_id: 'S2', chunk_id: 'two' }] :
      generation_status === 'partial' ? [citation] : [];
    return finish(route, input, { mode: 'generation', delivery: 'buffered', outcome: 'evidence',
      generation_status, answer, passages: [], citations }, answer);
  };
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(root);
  await page.getByLabel('Response mode').selectOption('generation');
  for (const [question, label] of [
    ['partial', 'Partial answer'], ['conflicting', 'Conflicting evidence'],
    ['ambiguous', 'Clarification needed'], ['insufficient_evidence', 'Insufficient evidence'],
  ]) {
    await page.getByRole('textbox', { name: 'Question' }).fill(question);
    await page.getByRole('button', { name: 'Send question' }).click();
    await expect(page.getByRole('article', { name: label })).toHaveCount(1);
  }
  await page.getByRole('textbox', { name: 'Question' }).fill('Return malformed evidence.');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect(page.getByText(/failed citation or evidence validation/)).toBeVisible();
  await expect(page.getByText('provisional secret')).toHaveCount(0);
  await expect(page.getByText('fabricated', { exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => window.document.documentElement.scrollWidth)).toBe(390);
});

test('stops a duplicate submission locally and fences a late response after expiry', async ({ page, context }) => {
  const { state, requests, finish } = await mock(context);
  let release!: () => void;
  const wait = new Promise<void>(resolve => { release = resolve; });
  state.reply = async (route, input) => {
    await wait;
    await finish(route, input).catch(() => {});
  };
  await page.goto(root);
  const question = page.getByRole('textbox', { name: 'Question' });
  await question.fill('A delayed question.');
  await page.getByRole('button', { name: 'Send question' }).click();
  await expect.poll(() => requests.length).toBe(1);
  await question.press('Control+Enter');
  expect(requests).toHaveLength(1);
  await page.getByRole('button', { name: 'Stop request' }).click();
  await expect(page.getByText(/Stopped waiting/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Retry same request' })).toBeEnabled();
  state.expired = true;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(page.getByRole('heading', { name: 'Session expired' })).toBeVisible();
  release();
  await expect(page.getByRole('article', { name: 'Retrieved evidence' })).toHaveCount(0);
});
