import { test, expect } from '@playwright/test';
import path from 'path';
import { fileURLToPath } from 'url';
import { registerAndLogin } from './helpers';

const SAMPLE_PDF = path.join(
  path.dirname(fileURLToPath(import.meta.url)),
  'fixtures',
  'sample.pdf'
);

test('upload a PDF document and list it', async ({ page }) => {
  await registerAndLogin(page);

  await page.goto('/documents');
  await expect(page.getByRole('heading', { name: 'Documents' })).toBeVisible();

  await page.locator('input[type="file"]').setInputFiles(SAMPLE_PDF);

  // The document row should appear with a filename we can verify
  await expect(page.getByRole('region', { name: 'Saved documents' }).getByText('sample.pdf', { exact: true })).toBeVisible({
    timeout: 30_000,
  });
});

test('a mixed batch shows individual outcomes and lists only saved PDFs', async ({ page }) => {
  await registerAndLogin(page);
  await page.goto('/documents');
  const response = page.waitForResponse((r) => r.url().endsWith('/documents/upload-multi'));
  const { readFile } = await import('node:fs/promises');
  await page.getByLabel('Select PDF files').setInputFiles([
    { name: 'Valid.pdf', mimeType: 'application/octet-stream', buffer: await readFile(SAMPLE_PDF) },
    { name: 'Corrupt.pdf', mimeType: 'application/pdf', buffer: Buffer.from('not a PDF') },
  ]);
  expect((await response).status()).toBe(207);
  await expect(page.getByRole('heading', { name: 'Upload results' })).toBeVisible();
  await expect(page.getByRole('listitem').filter({ hasText: 'Corrupt.pdf' })).toContainText('not a readable PDF');
  const saved = page.getByRole('region', { name: 'Saved documents' });
  await expect(saved.getByText('Valid.pdf')).toBeVisible();
  await expect(saved.getByText('Corrupt.pdf')).toHaveCount(0);
});

test('reprocessing and deletion require confirmation and report completed outcomes', async ({ page }) => {
  await registerAndLogin(page);
  await page.goto('/documents');
  await page.getByLabel('Select PDF files').setInputFiles(SAMPLE_PDF);
  const saved = page.getByRole('region', { name: 'Saved documents' });
  await expect(saved.getByText('sample.pdf')).toBeVisible();
  page.once('dialog', (dialog) => dialog.accept());
  await saved.getByRole('button', { name: 'Reprocess sample.pdf' }).click();
  await expect(page.getByText('Document reprocessed and ready', { exact: true })).toBeVisible();
  const remove = saved.getByRole('button', { name: 'Delete sample.pdf' });
  page.once('dialog', (dialog) => dialog.dismiss());
  await remove.click();
  await expect(saved.getByText('sample.pdf')).toBeVisible();
  page.once('dialog', (dialog) => dialog.accept());
  await remove.click();
  await expect(page.getByText('Document deleted', { exact: true })).toBeVisible();
  await expect(page.getByText('No documents uploaded yet')).toBeVisible();
});

test('retry sends only the selected failed file in a mixed batch', async ({ page }) => {
  await registerAndLogin(page);
  await page.goto('/documents');
  await page.route('**/api/v1/documents/upload-multi', (route) => route.fulfill({ status: 207, json: {
    succeeded: 1, failed: 1,
    outcomes: [
      { original_filename: 'Saved before retry.pdf', success: true, status: 'ready', document_id: 'previous' },
      { original_filename: 'Retry only.pdf', success: false, status: 'rejected', error_code: 'upload_failed',
        error_message: 'The upload could not be saved. Try again.' },
    ],
  } }));
  const { readFile } = await import('node:fs/promises');
  const pdf = await readFile(SAMPLE_PDF);
  await page.getByLabel('Select PDF files').setInputFiles([
    { name: 'Saved before retry.pdf', mimeType: 'application/pdf', buffer: pdf },
    { name: 'Retry only.pdf', mimeType: 'application/pdf', buffer: pdf },
  ]);
  const retry = page.getByRole('button', { name: 'Retry upload' });
  await expect(retry).toBeVisible();
  const submitted = page.waitForRequest((request) => request.url().endsWith('/documents/upload'));
  await retry.click();
  const body = (await submitted).postData() ?? '';
  expect(body).toContain('filename="Retry only.pdf"');
  expect(body).not.toContain('Saved before retry.pdf');
  await expect(page.getByRole('region', { name: 'Saved documents' }).getByText('Retry only.pdf')).toBeVisible();
});
