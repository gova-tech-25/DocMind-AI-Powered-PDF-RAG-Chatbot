import { Page, test, expect } from '@playwright/test';
import { registerAndLogin, uniqueEmail } from './helpers';

const sessionKey = 'docmind.authSession';
const password = 'Password123!';

async function currentSession(page: Page) {
  return page.evaluate((key) => JSON.parse(localStorage.getItem(key) || '{}') as {
    access_token: string;
    refresh_token: string;
  }, sessionKey);
}

async function replaceAccessForTest(page: Page, accessToken: string) {
  await page.evaluate(({ key, token }) => {
    const session = JSON.parse(localStorage.getItem(key) || '{}');
    localStorage.setItem(key, JSON.stringify({ ...session, access_token: token }));
  }, { key: sessionKey, token: accessToken });
}

test('register, logout, and login flow', async ({ page }) => {
  const email = uniqueEmail();
  // Register a new account
  await page.goto('/register');
  await page.getByPlaceholder('John Doe').fill('Test User');
  await page.getByPlaceholder('you@example.com').fill(email);
  await page.getByPlaceholder('••••••').fill(password);
  await page.getByRole('button', { name: /create account/i }).click();

  // Redirected to the chat page once authenticated
  await expect(page).toHaveURL(/\/chat/, { timeout: 15_000 });
  await expect(page.getByRole('heading', { name: 'DocMind' })).toBeVisible();

  await page.reload();
  await expect(page.getByRole('heading', { name: 'DocMind' })).toBeVisible();
  const initial = await currentSession(page);
  expect(initial.refresh_token).toBeTruthy();

  // Log out
  const revocation = page.waitForResponse((response) => response.url().endsWith('/auth/logout'));
  await page.getByRole('button', { name: /log out/i }).click();
  await expect(page).toHaveURL(/\/login/, { timeout: 15_000 });
  expect((await revocation).status()).toBe(200);
  await expect.poll(() => page.evaluate((key) => localStorage.getItem(key), sessionKey)).toBeNull();
  const revoked = await page.request.post('/api/v1/auth/refresh', {
    data: { refresh_token: initial.refresh_token },
  });
  expect(revoked.status()).toBe(401);

  // Log back in with the same credentials
  await page.getByPlaceholder('you@example.com').fill(email);
  await page.getByPlaceholder('••••••').fill(password);
  await page.getByRole('button', { name: /sign in/i }).click();
  await expect(page).toHaveURL(/\/chat/, { timeout: 15_000 });
});

test('unauthenticated users are redirected to the login page', async ({ page }) => {
  await page.goto('/chat');
  await expect(page).toHaveURL(/\/login/, { timeout: 15_000 });
});

test('shows login and duplicate registration errors without trying to refresh', async ({ page }) => {
  const email = uniqueEmail();
  const created = await page.request.post('/api/v1/auth/register', { data: { email, password } });
  expect(created.status()).toBe(201);
  let refreshRequests = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/auth/refresh')) refreshRequests++;
  });

  await page.goto('/login');
  await page.getByPlaceholder('you@example.com').fill(email);
  await page.getByPlaceholder('••••••').fill('wrong');
  await page.getByRole('button', { name: /sign in/i }).click();
  await expect(page.getByText('Incorrect email or password')).toBeVisible();

  await page.goto('/register');
  await page.getByPlaceholder('you@example.com').fill(email);
  await page.getByPlaceholder('••••••').fill('short');
  await page.getByRole('button', { name: /create account/i }).click();
  await expect(page.getByText('Password must be at least 8 characters')).toBeVisible();
  await page.getByPlaceholder('••••••').fill('🚀'.repeat(19));
  await page.getByRole('button', { name: /create account/i }).click();
  await expect(page.getByText('Password must be at most 72 bytes in UTF-8')).toBeVisible();
  await page.getByPlaceholder('••••••').fill(password);
  await page.getByRole('button', { name: /create account/i }).click();
  await expect(page.getByText('Email already registered')).toBeVisible();
  expect(refreshRequests).toBe(0);
});

test('concurrent reloads share one refresh and keep both tabs authenticated', async ({ page, context }) => {
  await registerAndLogin(page);
  const other = await context.newPage();
  await other.goto('/chat');
  await expect(other.getByRole('heading', { name: 'DocMind' })).toBeVisible();
  const before = await currentSession(page);
  let refreshRequests = 0;
  context.on('request', (request) => {
    if (request.url().endsWith('/auth/refresh')) refreshRequests++;
  });

  await replaceAccessForTest(page, 'invalid-access-for-two-tabs');
  await Promise.all([page.reload(), other.reload()]);
  await expect(page.getByRole('heading', { name: 'DocMind' })).toBeVisible();
  await expect(other.getByRole('heading', { name: 'DocMind' })).toBeVisible();
  expect(refreshRequests).toBe(1);
  const after = await currentSession(page);
  expect(after.refresh_token).not.toBe(before.refresh_token);
  expect(await currentSession(other)).toEqual(after);
});

test('a revoked refresh redirects to login without a refresh loop', async ({ page }) => {
  await registerAndLogin(page);
  const session = await currentSession(page);
  const revoked = await page.request.post('/api/v1/auth/logout', {
    data: { refresh_token: session.refresh_token },
  });
  expect(revoked.status()).toBe(200);
  let refreshRequests = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/auth/refresh')) refreshRequests++;
  });
  await replaceAccessForTest(page, 'invalid-access-for-revoked-session');
  await page.reload();
  await expect(page).toHaveURL(/\/login$/);
  expect(refreshRequests).toBe(1);
  expect(await currentSession(page)).toEqual({});
});

test('streaming refreshes on a pre-stream 401 without replaying an accepted stream', async ({ page }) => {
  await registerAndLogin(page);
  const messagesLoaded = page.waitForResponse((response) =>
    /\/api\/v1\/chats\/[^/]+\/messages$/.test(response.url()));
  await page.locator('main').getByRole('button', { name: 'New Chat' }).click();
  await expect(page.getByPlaceholder('Ask about your documents...')).toBeVisible();
  await messagesLoaded;

  const stale = 'invalid-access-for-stream';
  const attempts: string[] = [];
  let refreshRequests = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/auth/refresh')) refreshRequests++;
  });
  await page.route('**/api/v1/query/stream', async (route) => {
    const authorization = route.request().headers()['authorization'];
    attempts.push(authorization);
    if (authorization === 'Bearer ' + stale) {
      await route.continue();
      return;
    }
    const profile = await page.request.get('/api/v1/auth/me', { headers: { authorization } });
    expect(profile.status()).toBe(200);
    const { request_id } = route.request().postDataJSON();
    await route.fulfill({
      contentType: 'text/event-stream',
      body: 'data: ' + JSON.stringify({ type: 'error', content: 'Synthetic provider failure', request_id }) + '\n\n',
    });
  });

  await replaceAccessForTest(page, stale);
  await page.getByPlaceholder('Ask about your documents...').fill('Synthetic streaming question');
  const accepted = page.waitForResponse((response) =>
    response.url().endsWith('/query/stream') && response.status() === 200);
  await page.getByRole('button', { name: 'Send message' }).click();
  expect(await (await accepted).finished()).toBeNull();
  await expect(page.getByRole('alert')).toContainText('Synthetic provider failure');
  await expect(page.getByRole('button', { name: 'Send message' })).toBeVisible();
  expect(attempts).toEqual(['Bearer ' + stale, 'Bearer ' + (await currentSession(page)).access_token]);
  expect(refreshRequests).toBe(1);
});

test('switching accounts clears data and drops a pending old-account response', async ({ page, context }) => {
  await registerAndLogin(page);
  const first = await currentSession(page);
  let releaseOldRequest!: () => void;
  const paused = new Promise<void>((resolve) => { releaseOldRequest = resolve; });
  let oldRequestReceived!: () => void;
  const oldRequest = new Promise<void>((resolve) => { oldRequestReceived = resolve; });
  let releaseNewDocuments!: () => void;
  const pendingDocuments = new Promise<void>((resolve) => { releaseNewDocuments = resolve; });
  let newDocumentsRequested!: () => void;
  const newDocumentsRequest = new Promise<void>((resolve) => { newDocumentsRequested = resolve; });
  await page.route(/\/api\/v1\/chats\/[^/]+\/messages$/, async (route) => {
    if (route.request().headers()['authorization'] !== 'Bearer ' + first.access_token) {
      await route.continue();
      return;
    }
    oldRequestReceived();
    await paused;
    await route.fulfill({
      json: { messages: [{ id: 'old', role: 'assistant', content: 'Account A private message' }] },
    }).catch(() => undefined);
  });
  await page.route(/\/api\/v1\/documents\/(?:\?|$)/, async (route) => {
    const isFirst = route.request().headers()['authorization'] === 'Bearer ' + first.access_token;
    if (!isFirst) {
      newDocumentsRequested();
      await pendingDocuments;
    }
    await route.fulfill({ json: { documents: [{
      id: isFirst ? 'a' : 'b',
      original_filename: isFirst ? 'Account A private.pdf' : 'Account B private.pdf',
      file_size: 100,
      page_count: 1,
      chunk_count: 1,
      status: 'ready',
      created_at: new Date().toISOString(),
    }], total: 1 } });
  });

  try {
    await page.locator('main').getByRole('button', { name: 'New Chat' }).click();
    await oldRequest;
    const oldChatUrl = page.url();
    await expect(page.locator('aside nav').getByText('New Chat')).toBeVisible();
    await page.getByRole('button', { name: 'Documents', exact: true }).click();
    await expect(page.getByText('Account A private.pdf')).toBeVisible();

    const other = await context.newPage();
    await registerAndLogin(other);
    await newDocumentsRequest;
    await expect(page.getByText('Account A private.pdf')).toHaveCount(0);
    releaseNewDocuments();
    await expect(page.getByText('Account B private.pdf')).toBeVisible();
    await expect(page.getByText('Account A private.pdf')).toHaveCount(0);
    await expect(page.locator('aside nav').getByText('New Chat')).toHaveCount(0);

    releaseOldRequest();
    await page.goBack();
    await expect(page).toHaveURL(oldChatUrl);
    await expect(page.getByText('Failed to load messages. Please try again.')).toBeVisible();
    await expect(page.getByText('Account A private message')).toHaveCount(0);
  } finally {
    releaseOldRequest();
    releaseNewDocuments();
  }
});
