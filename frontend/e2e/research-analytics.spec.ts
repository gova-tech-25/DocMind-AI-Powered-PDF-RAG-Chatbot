import { expect, test } from '@playwright/test';

const benchmark = {
  profile: 'dense-r51', dataset_versions: ['docmind-dense-v1.0.0'], pipeline: 'v1',
  evaluator: 'dense-v1.0', method: 'deterministic_fixture',
  metrics: [
    { metric: 'precision_at_k', split: 'held_out', k: 4, stratum: 0, unit: 'fraction',
      status: 'available', value: 0.333, denominator: 9, coverage: 0.75 },
  ],
};
const dates = ['2026-12-07', '2026-11-30', '2026-11-23', '2026-11-16', '2026-11-09'];
const presets = ['latest', 'previous', 'two_weeks_back', 'three_weeks_back'];
const counts = { lower: 120, upper: 158 };
const withheld = { status: 'suppressed', samples: null, unavailable_samples: null, bins: [], p50: null, p95: null };
function week(preset: string) {
  const index = presets.indexOf(preset);
  return {
    version: 1, storage: 'available', window: preset, week_start_utc: dates[index], week_end_exclusive_utc:
      index === 0 ? '2026-12-14' : dates[index - 1], aggregation_cutoff_utc: '2026-12-15',
    volumes: [{ metric: 'query_volume', unit: 'operations', status: 'available', samples: counts },
      { metric: 'index_volume', unit: 'operations', status: 'suppressed', samples: null }],
    rates: [{ metric: 'query_failure', unit: 'fraction', status: 'available',
      numerator: { lower: 20, upper: 39 }, denominator: counts, fraction: { lower: 0.13, upper: 0.28 } }],
    distributions: [
      { metric: 'query_elapsed', dimension: 'all', unit: 'milliseconds', status: 'available',
        samples: counts, unavailable_samples: { lower: 0, upper: 0 },
        bins: [{ label: '25', bounds: { lower: 25, upper: 50 }, count: counts },
          { label: '0', bounds: { lower: 0, upper: 1 }, count: { lower: 0, upper: 0 } }],
        p50: { lower: 25, upper: 50 }, p95: null },
      { metric: 'prompt_tokens', dimension: 'exact_local', unit: 'tokens', ...withheld },
      { metric: 'prompt_tokens', dimension: 'estimated', unit: 'tokens', ...withheld },
    ],
  };
}

test('anonymous dashboard shows released intervals, denominators and controlled benchmarks', async ({ page }) => {
  const visits: string[] = [];
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    visits.push(url.pathname);
    expect(await route.request().headerValue('cookie')).toBeNull();
    if (url.pathname.endsWith('/weekly')) return route.fulfill({ json: week(url.searchParams.get('week')!) });
    if (url.pathname.endsWith('/benchmarks')) return route.fulfill({ json: { version: 1, storage: 'available', profiles: [benchmark] } });
    return route.fulfill({ status: 404 });
  });
  await page.addInitScript(() => { document.cookie = 'synthetic=unrelated'; });
  await page.goto('/analytics');
  await expect(page.getByRole('heading', { name: 'Research analytics' })).toBeFocused();
  await expect(page.getByText('120–158', { exact: true }).first()).toBeVisible();
  await expect(page.getByText('20–39 of 120–158 operations', { exact: true })).toBeVisible();
  await expect(page.getByText('Suppressed', { exact: true }).first()).toBeVisible();
  await expect(page.getByText('25–50 ms', { exact: true })).toBeVisible();
  await expect(page.getByText('No measured results available.', { exact: true })).toBeVisible();
  await expect(page.getByRole('strong').filter({ hasText: /^33\.3%$/ })).toBeVisible();
  await expect(page.getByText(/Unfiltered dense retrieval at K/)).toBeVisible();
  await page.getByText('End-to-end query time', { exact: true }).click();
  await expect(page.getByText(/p95 Unsupported/)).toBeVisible();
  await expect(page.getByRole('cell', { name: '0', exact: true })).toBeVisible();
  expect(visits.every(path => path.startsWith('/api/v1/research/'))).toBe(true);
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});

test('mobile keyboard controls preserve disclosed tables and distinct sealed-week trend', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const requested: string[] = [];
  await page.route('**/api/v1/research/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/weekly')) {
      const preset = url.searchParams.get('week')!;
      requested.push(preset);
      return route.fulfill({ json: week(preset) });
    }
    return route.fulfill({ json: { version: 1, storage: 'available', profiles: [benchmark] } });
  });
  await page.goto('/analytics');
  await expect(page.getByRole('strong').filter({ hasText: /^33\.3%$/ })).toBeVisible();
  const results = page.getByText('Result table', { exact: true });
  await results.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('rowheader', { name: 'Precision' })).toBeVisible();
  await page.getByRole('combobox', { name: 'Reporting window' }).selectOption('previous');
  await expect(page.getByText(/UTC week 2026-11-30/)).toBeVisible();
  await page.getByRole('button', { name: 'Load weekly trend' }).click();
  await expect(page.getByRole('rowheader', { name: '2026-11-16' })).toBeVisible();
  expect(requested).toEqual(['latest', 'previous', ...presets]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test('keeps adapter, storage, empty and version states distinct and leaves workspace navigation available', async ({ page }) => {
  let state = 'adapter';
  await page.route('**/api/v1/research/**', async route => {
    const url = new URL(route.request().url());
    if (state === 'adapter') return route.fulfill({ status: 404 });
    if (state === 'offline') return route.fulfill({ status: 503 });
    const version = state === 'unsupported' ? 2 : 1;
    return route.fulfill({ json: url.pathname.endsWith('/benchmarks')
      ? { version, storage: state === 'unsupported' ? 'available' : state, profiles: [] }
      : { ...week('latest'), version, storage: state === 'unsupported' ? 'available' : state } });
  });
  await page.goto('/analytics');
  await expect(page.getByText('Analytics adapter is disabled.').first()).toBeVisible();
  for (const [kind, label] of [
    ['disabled', 'Research storage is disabled.'],
    ['empty', 'No recorded data is available for this view.'],
    ['unsupported', 'This analytics contract version is unsupported.'],
    ['offline', 'Research analytics is temporarily unavailable.'],
  ]) {
    state = kind;
    await page.reload();
    await expect(page.getByText(label, { exact: true }).first()).toBeVisible();
  }
  await page.route('**/api/v1/session', route => route.fulfill({ status: 401 }));
  await page.getByRole('link', { name: 'Back to workspace' }).click();
  await expect(page.getByRole('button', { name: 'Start anonymous session' })).toBeVisible();
});
