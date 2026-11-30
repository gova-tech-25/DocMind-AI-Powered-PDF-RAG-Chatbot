import { test, expect } from '@playwright/test';
import { registerAndLogin } from './helpers';

test('create a new chat from the empty state', async ({ page }) => {
  await registerAndLogin(page);

  // Empty state "New Chat" button (scoped to main to avoid the sidebar button)
  await page.locator('main').getByRole('button', { name: /new chat/i }).click();
  await expect(page).toHaveURL(/\/chat\/[0-9a-f]{24}/, { timeout: 15_000 });

  // The chat input should now be available
  await expect(page.getByPlaceholder('Ask about your documents...')).toBeVisible();

  // The new chat appears in the sidebar chat list
  await expect(page.locator('aside nav').getByText('New Chat', { exact: true })).toBeVisible();
});

test('reopened messages display the cited source ID, filename, and page', async ({ page }) => {
  await registerAndLogin(page);
  await page.locator('main').getByRole('button', { name: /new chat/i }).click();
  await expect(page).toHaveURL(/\/chat\/[0-9a-f]{24}/);

  const chatId = new URL(page.url()).pathname.split('/').pop();
  await page.route(`**/api/v1/chats/${chatId}/messages`, (route) => route.fulfill({
    json: {
      messages: [{
        id: 'saved-answer',
        role: 'assistant',
        content: 'The policy describes vacation days [S2].',
        sources: [{ source_id: 'S2', file: 'Synthetic handbook.pdf', page: 5 }],
      }, {
        id: 'legacy-answer',
        role: 'assistant',
        content: 'An older cited answer.',
        sources: [{ file: 'Archive.pdf', page: 2 }],
      }],
    },
  }));

  await page.reload();
  await expect(page.getByText('The policy describes vacation days [S2].')).toBeVisible();
  await expect(page.getByText('[S2] Synthetic handbook.pdf p.5', { exact: true })).toBeVisible();
  await expect(page.getByText('Archive.pdf p.2', { exact: true })).toBeVisible();
});
