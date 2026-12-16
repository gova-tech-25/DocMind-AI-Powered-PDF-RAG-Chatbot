import { expect, test, type BrowserContext, type Route } from '@playwright/test';

const BASE = '/api/v1/session';
const CSRF = 'B'.repeat(43);
const CONVERSATION = `chat_${'a'.repeat(32)}`;
const fixtures = ['first.pdf', 'second.pdf', 'third.pdf'];
const file = (name: string) => ({ name, mimeType: 'application/pdf', buffer: Buffer.from('%PDF-test') });
const id = (index: number) => `doc_${String(index + 1).padStart(32, '0')}`;
const row = (index: number, status = 'ready') => ({
  id: id(index), filename: fixtures[index], status, file_size: 1200, page_count: status === 'ready' ? 1 : 0,
  chunk_count: status === 'ready' ? 2 : 0, created_at: 1, updated_at: 1,
});

async function fixture(context: BrowserContext, initial: ReturnType<typeof row>[] = []) {
  const rows = [...initial];
  const events: string[] = [];
  const state = {
    ids: [] as string[], conversation: false, expired: false,
    upload: undefined as ((route: Route) => Promise<void>) | undefined,
    indexing: undefined as ((route: Route) => Promise<void>) | undefined,
    onSelectionRead: undefined as (() => void) | undefined,
  };
  const expires = new Date(Date.now() + 3_600_000).toISOString();
  await context.route(/\/api\/v1\/session(?:[/?]|$)/, async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice(BASE.length);
    const method = request.method();
    events.push(`${method} ${path}`);
    if (state.expired) return route.fulfill({ status: 401 });
    if (method !== 'GET' && request.headers()['x-docmind-csrf'] !== CSRF) return route.fulfill({ status: 403 });
    if (!path) return route.fulfill({ json: { status: 'active', expires_at: expires, csrf_token: CSRF } });
    if (path === '/documents') return route.fulfill({ json: rows });
    if (path === '/conversations') {
      if (method === 'POST') {
        state.conversation = true;
        return route.fulfill({ status: 201, json: { id: CONVERSATION, title: 'Document workspace' } });
      }
      return route.fulfill({ json: {
        items: state.conversation ? [{ id: CONVERSATION, title: 'Document workspace' }] : [], next_after: null,
      } });
    }
    if (path === `/conversations/${CONVERSATION}/documents`) {
      if (method === 'GET') state.onSelectionRead?.();
      if (method === 'PUT') state.ids = request.postDataJSON().document_ids;
      return route.fulfill({ json: { document_ids: state.ids } });
    }
    if (path.endsWith('/index')) {
      if (state.indexing) return state.indexing(route);
      const index = rows.findIndex(item => path.includes(item.id));
      const ready = { ...rows[index], status: 'ready', page_count: 1, chunk_count: 2 };
      rows[index] = ready;
      return route.fulfill({ json: ready });
    }
    if (path === '/documents/upload' || path === '/documents/upload-multi') {
      if (state.upload) return state.upload(route);
      const body = request.postDataBuffer()?.toString() ?? '';
      if (path.endsWith('-multi')) {
        expect(body.match(/name="files"/g)).toHaveLength(2);
        const added = row(1, 'processing');
        rows.push(added);
        return route.fulfill({ json: [
          { document: added, error: null }, { document: null, error: 'session_document_quota' },
        ] });
      }
      expect(body).toContain('name="file"');
      const added = row(0, 'processing');
      rows.push(added);
      return route.fulfill({ status: 201, json: added });
    }
    if (method === 'DELETE') {
      const index = rows.findIndex(item => path.endsWith(item.id));
      state.ids = state.ids.filter(id => id !== rows[index].id);
      rows[index] = { ...rows[index], status: 'deleting' };
      return route.fulfill({ status: 204 });
    }
    return route.fulfill({ status: 404 });
  });
  return { rows, state, events, expires };
}

test('uploads one PDF and a mixed batch and only selects indexed PDFs', async ({ page, context }) => {
  const server = await fixture(context);
  await page.goto('/documents');
  const input = page.locator('input[type=file]');
  await expect(page.getByRole('button', { name: 'Add PDFs' })).toBeEnabled();
  await input.setInputFiles(file(fixtures[0]));
  await expect(page.getByRole('checkbox', { name: `Select ${fixtures[0]}` })).toBeDisabled();
  await page.getByRole('button', { name: 'Index PDF', exact: true }).click();
  await expect(page.getByRole('checkbox', { name: `Select ${fixtures[0]}` })).toBeEnabled();
  await input.setInputFiles([file(fixtures[1]), file(fixtures[2])]);
  await expect(page.getByText(/reached its PDF count limit/)).toBeVisible();
  await expect(page.getByRole('checkbox', { name: `Select ${fixtures[1]}` })).toBeDisabled();
  expect(server.events.filter(action => action.startsWith('POST /documents'))).toEqual([
    'POST /documents/upload', `POST /documents/${id(0)}/index`, 'POST /documents/upload-multi',
  ]);
});

test('rejects types and oversized files before transfer and supports mobile keyboard and drop', async ({ page, context }) => {
  const server = await fixture(context);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/documents');
  const add = page.getByRole('button', { name: 'Add PDFs' });
  await expect(add).toBeEnabled();
  await add.focus();
  const chooser = page.waitForEvent('filechooser');
  await page.keyboard.press('Enter');
  await (await chooser).setFiles(file('reject.txt'));
  await expect(page.getByText(/Choose a nonempty PDF/)).toBeVisible();
  await page.locator('.dm-drop').evaluate(target => {
    const payload = new DataTransfer();
    payload.items.add(new File([new Uint8Array(50 * 1024 * 1024 + 1)], 'large.pdf'));
    target.dispatchEvent(new DragEvent('drop', { bubbles: true, dataTransfer: payload }));
  });
  await expect(page.getByText(/exceeds 50 MiB/)).toBeVisible();
  expect(server.events.filter(event => event.includes('/upload'))).toEqual([]);
  await page.locator('.dm-drop').evaluate(target => {
    const payload = new DataTransfer();
    payload.items.add(new File(['%PDF-test'], 'first.pdf', { type: 'application/pdf' }));
    target.dispatchEvent(new DragEvent('drop', { bubbles: true, dataTransfer: payload }));
  });
  await expect(page.getByRole('checkbox', { name: 'Select first.pdf' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test('restores saved scope and withdraws selected PDFs with confirmation', async ({ page, context }) => {
  const server = await fixture(context, [row(0), row(1)]);
  await page.goto('/documents');
  const first = page.getByRole('checkbox', { name: 'Select first.pdf' });
  const second = page.getByRole('checkbox', { name: 'Select second.pdf' });
  await first.click();
  await expect(first).toBeChecked();
  await second.click();
  await expect(second).toBeChecked();
  expect(server.state.ids).toEqual([id(0), id(1)]);
  await page.reload();
  await expect(first).toBeChecked();
  await expect(second).toBeChecked();
  await expect(page.getByRole('link', { name: 'Download first.pdf' })).toHaveAttribute('href',
    `${BASE}/documents/${id(0)}/content`);
  await page.getByRole('button', { name: 'Delete first.pdf' }).click();
  await expect(page.getByRole('button', { name: 'Go back' })).toBeFocused();
  await page.getByRole('button', { name: 'Delete PDF', exact: true }).click();
  await expect(first).toBeDisabled();
  await expect(first).not.toBeChecked();
  await expect(second).toBeChecked();
  expect(server.state.ids).toEqual([id(1)]);
  await page.goto('/documents?conversation=invalid');
  await expect(page.getByText('Document selection unavailable.').last()).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Select second.pdf' })).toBeDisabled();
  await page.goto('/documents');
  await expect(second).toBeChecked();
  await page.getByRole('button', { name: 'Clear selection' }).click();
  await expect(second).not.toBeChecked();
  expect(server.state.ids).toEqual([]);
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});

test('rejects a stale selection change and reconciles the peer’s saved scope', async ({ page, context }) => {
  const server = await fixture(context, [row(0), row(1)]);
  server.state.conversation = true;
  await page.goto('/documents');
  const first = page.getByRole('checkbox', { name: 'Select first.pdf' });
  await expect(first).toBeEnabled();
  server.state.onSelectionRead = () => { server.state.ids = [id(1)]; };
  await first.click();
  await expect(page.getByText('The saved selection changed. Review the current selection and try again.')).toBeVisible();
  await expect(first).not.toBeChecked();
  await expect(page.getByRole('checkbox', { name: 'Select second.pdf' })).toBeChecked();
  expect(server.events.filter(event => event.startsWith('PUT'))).toEqual([]);
});

test('stops a browser upload, suppresses duplicate submissions and reconciles an accepted row', async ({ page, context }) => {
  const server = await fixture(context);
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  server.state.upload = async route => {
    server.rows.push(row(0, 'processing'));
    await pending;
    await route.abort().catch(() => {});
  };
  await page.goto('/documents');
  await expect(page.getByRole('button', { name: 'Add PDFs' })).toBeEnabled();
  const input = page.locator('input[type=file]');
  await input.setInputFiles(file(fixtures[0]));
  await expect(page.getByRole('button', { name: 'Stop request' })).toBeVisible();
  await expect.poll(() => server.rows.length).toBe(1);
  await input.setInputFiles(file(fixtures[0]));
  await expect(page.getByRole('button', { name: 'Add PDFs' })).toBeDisabled();
  await page.getByRole('button', { name: 'Stop request' }).click();
  release();
  await expect(page.getByText(/Upload outcome unknown/)).toBeVisible();
  await expect(page.getByRole('checkbox', { name: 'Select first.pdf' })).toBeVisible();
  expect(server.events.filter(event => event.includes('/upload'))).toHaveLength(1);
});

test('polls passively and discards late index results when the session expires', async ({ page, context }) => {
  await page.clock.install();
  const server = await fixture(context, [row(0, 'processing')]);
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  server.state.indexing = async route => {
    await pending;
    await route.fulfill({ json: row(0) }).catch(() => {});
  };
  await page.goto('/documents');
  const index = page.getByRole('button', { name: 'Index PDF' });
  await expect(index).toBeEnabled();
  const reads = server.events.filter(event => event === 'GET /documents').length;
  await page.clock.fastForward(15_100);
  await expect.poll(() => server.events.filter(event => event === 'GET /documents').length).toBeGreaterThan(reads);
  await expect(page.locator('time')).toHaveAttribute('datetime', new Date(server.expires).toISOString());
  await index.click();
  await expect(page.getByRole('button', { name: 'Stop request' })).toBeVisible();
  server.state.expired = true;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(page.getByRole('heading', { name: 'Session expired' })).toBeVisible();
  release();
  await expect(page.getByRole('list', { name: 'Session PDFs' })).toHaveCount(0);
  expect(server.events).not.toContain('POST /activity');
});
