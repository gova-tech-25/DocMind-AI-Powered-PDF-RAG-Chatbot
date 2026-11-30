import { test, expect, type Page } from '@playwright/test';
import { registerAndLogin, uniqueEmail } from './helpers';

type TestWindow = Window & { streamAttempts: string[]; finishMockStream: () => void };

async function openChat(page: Page) {
  await page.locator('main').getByRole('button', { name: 'New Chat' }).click();
  await expect(page.getByPlaceholder('Ask about your documents...')).toBeVisible();
}

async function mockStream(page: Page, scenario: 'fragmented' | 'hold' | 'retry') {
  await page.evaluate((kind) => {
    const browser = window as TestWindow;
    browser.streamAttempts = [];
    sessionStorage.setItem('abortedTestStreams', '0');
    const realFetch = window.fetch.bind(window);
    window.fetch = (input, init) => {
      if (typeof input !== 'string' || !input.endsWith('/query/stream')) return realFetch(input, init);
      const { request_id } = JSON.parse(String(init?.body));
      browser.streamAttempts.push(request_id);
      const encoder = new TextEncoder();
      const frame = (data: object) => 'data: ' + JSON.stringify({ request_id, ...data }) + '\r\n\r\n';
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          const start = frame({ type: 'start', mode: 'native' });
          const abort = () => {
            sessionStorage.setItem('abortedTestStreams', String(1 + Number(sessionStorage.getItem('abortedTestStreams'))));
            controller.error(init?.signal?.reason);
          };
          init?.signal?.addEventListener('abort', abort, { once: true });
          const finish = () => {
            init?.signal?.removeEventListener('abort', abort);
            controller.close();
          };
          if (kind === 'hold') {
            controller.enqueue(encoder.encode(start + frame({ type: 'delta', content: 'Unfinished browser preview' })));
            return;
          }
          if (kind === 'retry') {
            if (browser.streamAttempts.length === 1) {
              controller.enqueue(encoder.encode(start + frame({ type: 'delta', content: 'Lost response' })));
            } else {
              controller.enqueue(encoder.encode(start + frame({
                type: 'complete',
                result: { answer: 'Recovered answer [S1].', message_id: 'mock-recovered', sources: [
                  { source_id: 'S1', file: 'Proof.pdf', page: 2 },
                ] },
              })));
            }
            finish();
            return;
          }
          const multiline = 'data: {"type":"delta",\r\ndata: "request_id":"' + request_id +
            '","content":"Café preview [S9]."}\r\n\r\n';
          const bytes = encoder.encode(start + 'data: {malformed}\r\n\r\n' + multiline);
          // Break both a UTF-8 codepoint and a CRLF delimiter across reads.
          const utf8 = bytes.indexOf(0xc3);
          controller.enqueue(bytes.slice(0, utf8 + 1));
          controller.enqueue(bytes.slice(utf8 + 1, bytes.length - 1));
          controller.enqueue(bytes.slice(bytes.length - 1));
          browser.finishMockStream = () => {
            controller.enqueue(encoder.encode(frame({
              type: 'complete',
              result: {
                answer: "I couldn't find that information in the uploaded documents.",
                message_id: 'mock-final',
                sources: [],
              },
            }) + frame({ type: 'delta', content: 'Late text' })));
            finish();
          };
        },
      });
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
    };
  }, scenario);
}

async function ask(page: Page) {
  await page.getByPlaceholder('Ask about your documents...').fill('Synthetic streaming question');
  await page.getByRole('button', { name: 'Send message' }).click();
}

test('fragmented SSE decodes UTF-8 and multiline data, and the final answer replaces provisional text', async ({ page }) => {
  await registerAndLogin(page);
  await openChat(page);
  await mockStream(page, 'fragmented');
  await ask(page);

  await expect(page.getByText('Café preview [S9].')).toBeVisible();
  await expect(page.getByText(/provisional text/)).toBeVisible();
  await page.evaluate(() => (window as TestWindow).finishMockStream());
  await expect(page.getByText("I couldn't find that information in the uploaded documents.")).toHaveCount(1);
  await expect(page.getByText('Café preview [S9].')).toHaveCount(0);
  await expect(page.getByText('Late text')).toHaveCount(0);
  await expect(page.getByText('Sources:')).toHaveCount(0);
});

test('Stop aborts the request and removes provisional text', async ({ page }) => {
  await registerAndLogin(page);
  await openChat(page);
  await mockStream(page, 'hold');
  await ask(page);
  await expect(page.getByText('Unfinished browser preview')).toBeVisible();
  await page.getByRole('button', { name: 'Stop streaming' }).click();
  await expect(page.locator('main').getByRole('status')).toContainText('Generation stopped.');
  await expect(page.getByText('Unfinished browser preview')).toHaveCount(0);
  expect(await page.evaluate(() => sessionStorage.getItem('abortedTestStreams'))).toBe('1');
});

for (const transition of ['navigation', 'logout', 'account switch'] as const) {
  test(transition + ' aborts an active old-chat stream', async ({ page, context }) => {
    await registerAndLogin(page);
    await openChat(page);
    await mockStream(page, 'hold');
    await ask(page);
    await expect(page.getByText('Unfinished browser preview')).toBeVisible();
    if (transition === 'navigation') {
      await page.getByRole('button', { name: 'Documents' }).click();
      await expect(page).toHaveURL(/\/documents/);
    } else if (transition === 'logout') {
      await page.getByRole('button', { name: 'Log out' }).click();
      await expect(page).toHaveURL(/\/login/);
    } else {
      const second = await page.request.post('/api/v1/auth/register', { data: {
        email: uniqueEmail(), password: 'SyntheticPassword123!', full_name: 'Second Streaming User',
      } });
      expect(second.status()).toBe(201);
      const otherTab = await context.newPage();
      await otherTab.goto('/');
      await otherTab.evaluate((tokens) => {
        localStorage.setItem('docmind.authSession', JSON.stringify({ ...tokens, id: crypto.randomUUID() }));
      }, await second.json());
      await expect(page.getByText('Second Streaming User')).toBeVisible();
      await otherTab.close();
    }
    await expect.poll(() => page.evaluate(() => sessionStorage.getItem('abortedTestStreams'))).toBe('1');
    await expect(page.getByText('Unfinished browser preview')).toHaveCount(0);
  });
}

test('an accepted incomplete stream is retried only by the user with the same request ID', async ({ page }) => {
  await registerAndLogin(page);
  await openChat(page);
  await mockStream(page, 'retry');
  await ask(page);

  await expect(page.getByRole('alert')).toContainText('ended before a final answer');
  expect(await page.evaluate(() => (window as TestWindow).streamAttempts.length)).toBe(1);
  await page.getByRole('button', { name: 'Retry answer' }).click();
  await expect(page.getByText('Recovered answer [S1].')).toHaveCount(1);
  await expect(page.getByText('[S1] Proof.pdf p.2')).toHaveCount(1);
  expect(await page.evaluate(() => {
    const attempts = (window as TestWindow).streamAttempts;
    return attempts.length === 2 && attempts[0] === attempts[1];
  })).toBe(true);
});
