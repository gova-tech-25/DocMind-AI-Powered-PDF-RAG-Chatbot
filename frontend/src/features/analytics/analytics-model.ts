import { windows, type AnalyticsResult, type BenchmarkMetric, type BenchmarkProfile, type Weekly } from './analytics-api';

const numbers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const percent = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 2 });

export function formatRange(value: { lower: number; upper: number | null }, unit = '') {
  if (value.upper === null) return `${numbers.format(value.lower)}+${unit}`;
  if (value.lower === value.upper) return numbers.format(value.lower) + unit;
  return `${numbers.format(value.lower)}–${numbers.format(value.upper)}${unit}`;
}

export function formatRate(value: { lower: number; upper: number | null }) {
  return value.upper === null ? 'Unavailable' : value.lower === value.upper ? percent.format(value.lower)
    : `${percent.format(value.lower)}–${percent.format(value.upper)}`;
}

export function compatible(
  left: BenchmarkProfile, a: BenchmarkMetric, right: BenchmarkProfile, b: BenchmarkMetric,
) {
  return left.profile === right.profile && left.evaluator === right.evaluator && left.method === right.method &&
    left.dataset_versions.join() === right.dataset_versions.join() &&
    a.metric === b.metric && a.split === b.split && a.k === b.k && a.stratum === b.stratum && a.unit === b.unit &&
    a.denominator === b.denominator;
}

const WEEK = 7 * 86_400_000;
export function distinctWeeks(results: AnalyticsResult<Weekly>[]) {
  // Refuse a partially rolled set of relative windows around the weekly cutoff.
  const reports = results.flatMap((result, index) => result.kind === 'ready' && result.data.week_start_utc
    && result.data.window === windows[index] ? [{ index, week: result.data }] : []);
  const anchors = reports.map(({ index, week }) => Date.parse(week.week_start_utc!) + index * WEEK);
  return anchors.every(anchor => anchor === anchors[0]) ? reports.map(item => item.week).reverse() : null;
}
