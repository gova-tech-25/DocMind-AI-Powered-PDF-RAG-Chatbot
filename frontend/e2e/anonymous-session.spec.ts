import { expect, test, type BrowserContext } from '@playwright/test';

const CSRF = 'A'.repeat(43);
const BASE = '/api/v1/session';

async function mockSession(context: BrowserContext, initiallyActive = false) {
  let active = initiallyActive;
  let expires = Date.now() + 3_600_000;
  let offline = false;
  const mutations: { path: string; method: string; csrf?: string; body: string | null }[] = [];
  const apiPaths: string[] = [];
  await context.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    apiPaths.push(path);
    if (path !== BASE && path !== `${BASE}/activity`) return route.fulfill({ status: 404 });
    if (offline) return route.abort();
    const method = request.method();
    const csrf = request.headers()['x-docmind-csrf'];
    if (method !== 'GET') mutations.push({ path, method, csrf, body: request.postData() });
    if (method === 'POST' && path === BASE && !active) {
      active = true;
      return route.fulfill({ status: 201, json: { status: 'active', expires_at: new Date(expires).toISOString(), csrf_token: CSRF } });
    }
    if (!active) return route.fulfill({ status: 401 });
    if (method !== 'GET' && csrf !== CSRF) return route.fulfill({ status: 403 });
    if (method === 'DELETE') {
      active = false;
      return route.fulfill({ status: 204 });
    }
    if (path.endsWith('/activity')) expires += 60_000;
    return route.fulfill({ json: { status: 'active', expires_at: new Date(expires).toISOString(), csrf_token: CSRF } });
  });
  return {
    mutations, apiPaths, expire: () => { active = false; },
    setOffline: (value: boolean) => { offline = value; },
  };
}

test('production entry restores first and clears only legacy account keys', async ({ page, context }) => {
  const { apiPaths, mutations } = await mockSession(context);
  await page.addInitScript(() => {
    for (const key of ['docmind.authSession', 'access_token', 'refresh_token']) localStorage.setItem(key, 'synthetic');
    localStorage.setItem('test-unrelated', 'untouched');
  });
  const sockets: string[] = [];
  page.on('websocket', socket => sockets.push(socket.url()));
  await page.goto('/login');
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole('heading', { level: 1 })).toBeFocused();
  await expect(page.getByRole('button', { name: 'Start anonymous session' })).toBeVisible();
  for (const route of ['/register', '/settings']) {
    await page.goto(route);
    await expect(page).toHaveURL(/\/$/);
    await expect(page.getByRole('button', { name: 'Start anonymous session' })).toBeVisible();
  }
  const storage = await page.evaluate(() => ({ local: { ...localStorage }, session: { ...sessionStorage } }));
  expect(storage).toEqual({ local: { 'test-unrelated': 'untouched' }, session: {} });
  expect(mutations).toEqual([]);
  expect(apiPaths.every(path => path === BASE)).toBe(true);
  expect(sockets).toEqual([]);
});

test('starts explicitly, passively restores on refresh and only renews by intent', async ({ page, context }) => {
  const { mutations } = await mockSession(context);
  await page.goto('/');
  await page.getByRole('button', { name: 'Start anonymous session' }).click({ clickCount: 2 });
  await expect(page.getByRole('heading', { name: 'Conversation', exact: true })).toBeVisible();
  const deadline = await page.locator('time').getAttribute('datetime');
  await page.reload();
  await expect(page.locator('time')).toHaveAttribute('datetime', deadline!);
  expect(mutations).toEqual([{ method: 'POST', path: BASE, csrf: undefined, body: null }]);
  await page.getByRole('button', { name: 'Continue session' }).click();
  await expect(page.locator('time')).not.toHaveAttribute('datetime', deadline!);
  expect(mutations[1]).toEqual({ method: 'POST', path: `${BASE}/activity`, csrf: CSRF, body: null });
  expect(await page.evaluate(() => [Object.keys(localStorage), Object.keys(sessionStorage)])).toEqual([[], []]);
});

test('focus reconciles an expired session and clears the private workspace and chat URL', async ({ page, context }) => {
  const fixture = await mockSession(context, true);
  await page.goto('/chat/synthetic');
  await expect(page.getByRole('heading', { name: 'Conversation', exact: true })).toBeVisible();
  fixture.expire();
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(page.getByRole('heading', { name: 'Session expired' })).toBeFocused();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole('navigation', { name: 'Workspace' })).toHaveCount(0);
  expect(fixture.mutations).toEqual([]);
});

test('the inactivity deadline triggers only a passive validity check', async ({ page, context }) => {
  await page.clock.install({ time: new Date() });
  const fixture = await mockSession(context, true);
  await page.goto('/chat');
  await expect(page.getByRole('heading', { name: 'Conversation', exact: true })).toBeVisible();
  fixture.expire();
  await page.clock.fastForward(3_601_000);
  await expect(page.getByRole('heading', { name: 'Session expired' })).toBeVisible();
  expect(fixture.mutations).toEqual([]);
});

test('restore outage remains recoverable without creating or declaring expiry', async ({ page, context }) => {
  const fixture = await mockSession(context, true);
  fixture.setOffline(true);
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Session temporarily unavailable' })).toBeFocused();
  await expect(page.getByRole('button', { name: 'Start anonymous session' })).toHaveCount(0);
  fixture.setOffline(false);
  await page.getByRole('button', { name: 'Retry session check' }).click();
  await expect(page.getByRole('heading', { name: 'Conversation', exact: true })).toBeFocused();
  expect(fixture.mutations).toEqual([]);
});

test('two tabs share one bootstrap and both clear the workspace after an authorized end', async ({ page, context }) => {
  const fixture = await mockSession(context);
  const peer = await context.newPage();
  await Promise.all([page.goto('/'), peer.goto('/')]);
  await Promise.all([page, peer].map(async tab => {
    await tab.getByRole('button', { name: 'Start anonymous session' }).evaluate((button: HTMLButtonElement) => {
      button.click();
    });
  }));
  for (const tab of [page, peer]) {
    await expect(tab.getByRole('heading', { name: 'Conversation', exact: true })).toBeVisible();
  }
  await peer.getByRole('button', { name: 'End session' }).click();
  await peer.getByRole('dialog').getByRole('button', { name: 'End session' }).click();
  await expect(peer.getByRole('heading', { name: 'Session ended' })).toBeFocused();
  await expect(page.getByRole('heading', { name: 'Session expired' })).toBeVisible();
  expect(fixture.mutations).toEqual([
    { method: 'POST', path: BASE, csrf: undefined, body: null },
    { method: 'DELETE', path: BASE, csrf: CSRF, body: null },
  ]);
});

test('mobile keyboard navigation closes the drawer and moves focus to the selected workspace', async ({ page, context }) => {
  await mockSession(context, true);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/chat');
  const menu = page.getByRole('button', { name: 'Workspace menu' });
  await menu.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Workspace menu' });
  await expect(dialog.getByRole('button', { name: 'Close workspace menu' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menu).toBeFocused();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Tab');
  await page.keyboard.press('Tab');
  await expect(dialog.getByRole('link', { name: 'Documents' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: 'Documents', exact: true })).toBeFocused();
  await expect(dialog).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test('unknown frontend routes still show the not-found page', async ({ page, context }) => {
  await mockSession(context);
  await page.goto('/unrecognized-retirement-route');
  await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible();
});
