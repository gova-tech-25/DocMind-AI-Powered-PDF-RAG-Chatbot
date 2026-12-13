import { expect, test } from '@playwright/test';

const routes = ['/', '/login', '/register', '/chat', '/chat/legacy', '/documents', '/settings'];

for (const route of routes) {
  test(`transitions from ${route} without an account request`, async ({ page }) => {
    const calls: string[] = [];
    const sockets: string[] = [];
    const providerCalls: string[] = [];
    const navigations: string[] = [];
    const providerHosts = new Set([
      'generativelanguage.googleapis.com', 'api.groq.com', 'router.huggingface.co',
      'api-inference.huggingface.co',
    ]);
    page.on('websocket', socket => sockets.push(socket.url()));
    page.on('request', request => {
      const url = new URL(request.url());
      if (request.isNavigationRequest() && request.resourceType() === 'document') navigations.push(url.pathname);
      if (url.pathname.startsWith('/api/')) calls.push(request.method());
      if (providerHosts.has(url.hostname)) providerCalls.push(url.hostname);
    });
    await page.addInitScript(() => {
      if (sessionStorage.getItem('transition-seeded')) return;
      sessionStorage.setItem('transition-seeded', 'yes');
      for (const key of ['docmind.authSession', 'access_token', 'refresh_token']) localStorage.setItem(key, 'synthetic');
      localStorage.setItem('test-unrelated', 'untouched');
    });
    await page.goto(route);
    await expect(page.getByRole('heading', { level: 1 })).toContainText(/account/i);
    await expect(page).toHaveURL(new RegExp(`${route}$`));
    await expect(page.getByRole('button', { name: /sign in|register|log in/i })).toHaveCount(0);
    await expect.poll(() => page.evaluate(() =>
      ['docmind.authSession', 'access_token', 'refresh_token'].map(key => localStorage.getItem(key)),
    )).toEqual([null, null, null]);
    expect(await page.evaluate(() => localStorage.getItem('test-unrelated'))).toBe('untouched');
    await page.reload();
    await expect(page.getByRole('heading', { level: 1 })).toContainText(/account/i);
    expect(calls).toEqual([]);
    expect(sockets).toEqual([]);
    expect(providerCalls).toEqual([]);
    expect(navigations).toEqual([route, route]);
  });
}

test('unknown frontend routes still show the not-found page', async ({ page }) => {
  await page.goto('/unrecognized-retirement-route');
  await expect(page.getByRole('heading')).toContainText('404');
});
