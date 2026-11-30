
import { expect, test, type Page } from '@playwright/test';
import { registerAndLogin, uniqueEmail } from './helpers';

async function createChat(page: Page, title: string) {
  const token = await page.evaluate(
    () => JSON.parse(localStorage.getItem('docmind.authSession') ?? '{}').access_token as string,
  );
  const response = await page.request.post('/api/v1/chats/', {
    headers: { Authorization: 'Bearer ' + token },
    data: { title },
  });
  expect(response.status()).toBe(201);
  return (await response.json()).id as string;
}

test('public auth links navigate between sign-in and registration', async ({ page }) => {
  await page.goto('/login');
  await page.getByRole('link', { name: 'Sign up' }).click();
  await expect(page).toHaveURL(/\/register$/);
  await expect(page.getByRole('button', { name: 'Create Account' })).toBeVisible();
  await page.getByRole('link', { name: 'Sign in' }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByRole('button', { name: 'Sign In' })).toBeVisible();
});

test('protected and post-login navigation use fixed local destinations', async ({ page }) => {
  const email = uniqueEmail();
  const password = 'TestOnlyPassword123!';
  const external = new URL('https://example.invalid/next');
  await page.route(external.origin + '/**', (route) => route.abort());
  const externalRequests: string[] = [];
  page.on('request', (request) => {
    if (new URL(request.url()).origin === external.origin) externalRequests.push(request.url());
  });
  const created = await page.request.post('/api/v1/auth/register', { data: { email, password } });
  expect(created.status()).toBe(201);

  const next = new URLSearchParams({ next: external.href }).toString();
  await page.goto('/chat/000000000000000000000001?' + next);
  await expect(page).toHaveURL(/\/login$/);
  const origin = new URL(page.url()).origin;
  await page.goto('/login?' + next);
  await page.locator('input[type=email]').fill(email);
  await page.locator('input[type=password]').fill(password);
  await page.getByRole('button', { name: 'Sign In' }).click();
  await expect(page).toHaveURL(origin + '/chat');
  expect(externalRequests).toEqual([]);
});

test('chat deep links survive reload and history navigation to documents', async ({ page }) => {
  await registerAndLogin(page);
  const id = await createChat(page, 'Chat history check');
  const path = '/chat/' + id;

  const navigation = await page.goto(path);
  expect(navigation?.status()).toBe(200);
  await expect(page.locator('aside nav').getByText('Chat history check')).toBeVisible();
  await expect(page.getByPlaceholder('Ask about your documents...')).toBeVisible();
  await page.reload();
  await expect(page).toHaveURL(path);
  await expect(page.getByPlaceholder('Ask about your documents...')).toBeVisible();

  await page.getByRole('button', { name: 'Documents' }).click();
  await expect(page).toHaveURL(/\/documents$/);
  await page.goBack();
  await expect(page).toHaveURL(path);
  await expect(page.getByPlaceholder('Ask about your documents...')).toBeVisible();
  await page.goForward();
  await expect(page).toHaveURL(/\/documents$/);
  await expect(page.getByRole('heading', { name: 'Documents' })).toBeVisible();
});

test('missing chat IDs and unknown pages keep their recovery routes', async ({ page }) => {
  await registerAndLogin(page);
  for (const id of ['invalid-chat-id', '000000000000000000000000']) {
    const messageRequest = page.waitForResponse((response) =>
      new URL(response.url()).pathname === '/api/v1/chats/' + id + '/messages',
    );
    await page.goto('/chat/' + id);
    expect((await messageRequest).status()).toBe(404);
    await expect(page.getByText('Failed to load messages. Please try again.')).toBeVisible();
  }

  await page.goto('/chat');
  await expect(page.getByText('Start a new chat to begin.', { exact: false })).toBeVisible();
  await page.goto('/page-that-does-not-exist');
  await expect(page.getByRole('heading', { name: '404' })).toBeVisible();
  await page.getByRole('link', { name: 'Go Home' }).click();
  await expect(page).toHaveURL(/\/chat$/);
});

test('a previous chat response never renders in the chat opened afterward', async ({ page }) => {
  await registerAndLogin(page);
  const old = await createChat(page, 'First chat route');
  const next = await createChat(page, 'Second chat route');
  await page.reload();
  const sidebar = page.locator('aside nav');
  const pending = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  const sent = Promise.withResolvers<void>();
  const oldText = 'Message from the first chat';
  const nextText = 'Message from the second chat';

  await page.route('**/api/v1/chats/' + old + '/messages', async (route) => {
    pending.resolve();
    await release.promise;
    try {
      await route.fulfill({ json: { messages: [{ id: 'old', role: 'user', content: oldText }] } });
    } finally {
      sent.resolve();
    }
  });
  await page.route('**/api/v1/chats/' + next + '/messages', (route) =>
    route.fulfill({ json: { messages: [{ id: 'next', role: 'user', content: nextText }] } }),
  );
  try {
    await sidebar.getByText('First chat route', { exact: true }).click();
    await pending.promise;
    await sidebar.getByText('Second chat route', { exact: true }).click();
    await expect(page).toHaveURL('/chat/' + next);
    await expect(page.getByText(nextText, { exact: true })).toBeVisible();
  } finally {
    release.resolve();
  }
  await sent.promise;
  await expect(page.getByText(nextText, { exact: true })).toBeVisible();
  await expect(page.getByText(oldText, { exact: true })).toHaveCount(0);
});
