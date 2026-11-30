import { Page, expect } from '@playwright/test';

export function uniqueEmail(): string {
  return `user_${Date.now()}_${Math.random().toString(36).slice(2, 8)}@example.com`;
}

export async function registerAndLogin(page: Page, email = uniqueEmail()): Promise<string> {
  await page.goto('/register');
  await page.getByPlaceholder('John Doe').fill('Test User');
  await page.getByPlaceholder('you@example.com').fill(email);
  await page.getByPlaceholder('••••••').fill('Password123!');
  await page.getByRole('button', { name: /create account/i }).click();
  await expect(page).toHaveURL(/\/chat/, { timeout: 15_000 });
  return email;
}
