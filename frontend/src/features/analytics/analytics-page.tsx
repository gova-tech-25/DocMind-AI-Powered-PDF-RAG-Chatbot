import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowLeft, ChartNoAxesColumnIncreasing, Layers } from 'lucide-react';
import { Link } from 'react-router-dom';
import {
  readBenchmarks, readWeek, windowLabels, windows,
  type AnalyticsResult, type BenchmarkMetric, type BenchmarkProfile, type Distribution, type Range, type Weekly,
  type WindowPreset,
} from './analytics-api';
import { compatible, distinctWeeks, formatRange, formatRate } from './analytics-model';
import './analytics.css';

const stateLabels = {
  available: 'Available', unavailable: 'Unavailable', suppressed: 'Suppressed',
  loading: 'Loading research data…', disabled: 'Analytics adapter is disabled.',
  unsupported: 'This analytics contract version is unsupported.', failure: 'Research analytics is temporarily unavailable.',
};
const measurementLabels: Record<Distribution['metric'], string> = {
  query_embed: 'Query embedding', query_retrieve: 'Vector retrieval', query_context: 'Context preparation',
  query_elapsed: 'End-to-end query time', query_generation: 'Generation', query_validation: 'Response validation',
  query_first_response: 'First SSE response', provider_first_output: 'Provider first output',
  prompt_tokens: 'Input tokens', output_tokens: 'Output tokens', retrieved_evidence: 'Retrieved chunks',
  prompt_evidence: 'Included chunks', admission_rejections: 'Resource admission rejections',
  index_parse: 'PDF parsing', index_chunk: 'Chunking', index_embed: 'Document embedding',
  index_publish: 'Index publishing', index_elapsed: 'End-to-end indexing time',
};
const methodLabels = { all: '', exact_local: 'Exact · local', exact_provider: 'Exact · provider', estimated: 'Estimated' };
const splitLabels = { calibration: 'Calibration', held_out: 'Held out', authored_protocol: 'Authored protocol' };
const admissionLabels: Record<string, string> = {
  capacity: 'Capacity', wait_timeout: 'Wait timeout', quota: 'Quota', disk_headroom: 'Disk headroom', other: 'Other',
};
const scoreLabels: Record<BenchmarkMetric['metric'], string> = {
  precision_at_k: 'Precision', recall_at_k: 'Recall', mrr_at_k: 'Mean reciprocal rank',
  ndcg_at_k: 'nDCG', hit_rate_at_k: 'Hit rate', retrieval_latency_ms: 'Retrieval latency',
  context_retention: 'Evidence retention', citation_completeness: 'Citation completeness',
  citation_validity: 'Citation validity', supported_claim_rate: 'Supported claims',
  answer_correctness: 'Answer correctness', abstention_accuracy: 'Abstention accuracy',
  false_abstention_rate: 'False abstention rate',
};
const profileCopy = {
  'dense-r51': {
    title: 'Dense retrieval baseline', provenance: 'R5.1 labelled fixture spans with separate calibration and held-out splits.',
    config: 'Unfiltered dense retrieval at K = 1, 2, 4 and 8.',
  },
  'threshold-r52': {
    title: 'Relevance calibration baseline',
    provenance: 'Frozen original labels. An AI-assisted review saw aggregate results. Independent blind human validation remains pending.',
    config: 'Unfiltered dense retrieval at K = 4, with no fixed distance cutoff.',
  },
  'grounding-r55': {
    title: 'Context and grounding',
    provenance: 'Original retrieval labels and authored deterministic provider playback. Structural and authored results are separate from real-model semantic quality.',
    config: 'Dense retrieval at K = 4 with a 4,096-token context and 1,024 reserved for output in the controlled profile.',
  },
};

function useData<T>(load: (signal: AbortSignal) => Promise<AnalyticsResult<T>>) {
  const [state, setState] = useState<AnalyticsResult<T>>({ kind: 'loading' });
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    setState({ kind: 'loading' });
    void load(request.signal).then(result => {
      if (!request.signal.aborted) setState(result);
    });
    return () => request.abort();
  }, [load, revision]);
  return { state, retry: () => setRevision(value => value + 1) };
}

function Status({ kind, retry }: { kind: Exclude<AnalyticsResult<unknown>['kind'], 'ready'>; retry: () => void }) {
  return <div className="dm-analytics-state" role="status">
    <p>{stateLabels[kind]}</p>
    {kind === 'failure' && <button type="button" className="dm-button dm-quiet" onClick={retry}>Try again</button>}
  </div>;
}

function StorageStatus({ storage, retry }: { storage: Weekly['storage']; retry: () => void }) {
  if (storage === 'available') return null;
  if (storage === 'unavailable') return <Status kind="failure" retry={retry} />;
  return <p className="dm-analytics-state" role="status">{storage === 'disabled'
    ? 'Research storage is disabled.' : 'No recorded data is available for this view.'}</p>;
}

function Mark({ value, maximum }: { value: Range; maximum: number }) {
  return <div className="dm-analytics-track" aria-hidden="true">
    <span style={{ left: `${value.lower / maximum * 100}%`,
      width: `${((value.upper ?? maximum) - value.lower) / maximum * 100}%` }} />
  </div>;
}

function DistributionPanel({ data }: { data: Distribution }) {
  const label = measurementLabels[data.metric];
  const method = methodLabels[data.dimension];
  if (data.status !== 'available') return <p className="dm-analytics-measure">
    <span>{label}{method && ` · ${method}`}</span><strong>{stateLabels[data.status]}</strong>
  </p>;
  const maximum = Math.max(1, ...data.bins.map(item => item.count.upper));
  const unit = data.unit === 'milliseconds' ? ' ms' : ` ${data.unit}`;
  return <details className="dm-analytics-distribution">
    <summary>{label}{method && ` · ${method}`}</summary>
    <p className="dm-analytics-meta">
      {data.samples && `${formatRange(data.samples)} measured operations. `}
      {data.unavailable_samples && `${formatRange(data.unavailable_samples)} operations without a measurement.`}
    </p>
    {data.unit === 'milliseconds' && <p>
      Median (p50) {data.p50 ? formatRange(data.p50, unit) : 'Unsupported'} ·
      {' '}p95 {data.p95 ? formatRange(data.p95, unit) : 'Unsupported'}
    </p>}
    <div className="dm-analytics-table" tabIndex={0} role="region" aria-label={`${label} bucket table`}><table>
      <caption>{label} distribution</caption>
      <thead><tr><th scope="col">Bucket</th><th scope="col">Operations</th></tr></thead>
      <tbody>{data.bins.map(bin => <tr key={bin.label}>
        <th scope="row">{bin.bounds
          ? bin.bounds.upper === null ? formatRange(bin.bounds, unit) : `${bin.bounds.lower} to under ${bin.bounds.upper}${unit}`
          : data.unit === 'operations' ? admissionLabels[bin.label] ?? bin.label : bin.label + unit}</th>
        <td>{formatRange(bin.count)}<Mark value={bin.count} maximum={maximum} /></td>
      </tr>)}</tbody>
    </table></div>
  </details>;
}

function OperationalCards({ data }: { data: Weekly }) {
  const median = data.distributions.find(row => row.metric === 'query_elapsed');
  const items = [
    ['Processed query attempts', data.volumes.find(row => row.metric === 'query_volume')],
    ['PDF upload attempts', data.volumes.find(row => row.metric === 'upload_volume')],
    ['Document indexing attempts', data.volumes.find(row => row.metric === 'index_volume')],
  ] as const;
  return <div className="dm-analytics-cards">
    {items.map(([label, value]) => <div key={label} className="dm-analytics-card">
      <h3>{label}</h3>
      <strong>{value?.status === 'available' && value.samples ? formatRange(value.samples) : stateLabels[value?.status ?? 'unavailable']}</strong>
    </div>)}
    <div className="dm-analytics-card"><h3>Median query latency</h3>
      <strong>{median?.status === 'available' ? median.p50 ? formatRange(median.p50, ' ms') : 'Unsupported'
        : stateLabels[median?.status ?? 'unavailable']}</strong>
    </div>
  </div>;
}

function Measures({ data, metrics }: { data: Weekly; metrics: Distribution['metric'][] }) {
  return <>{data.distributions.filter(row => metrics.includes(row.metric)).map(row =>
    <DistributionPanel key={`${row.metric}:${row.dimension}`} data={row} />)}</>;
}

function Rates({ data, metrics }: { data: Weekly; metrics: Weekly['rates'][number]['metric'][] }) {
  const labels = {
    query_completion: 'Query completion', query_failure: 'Query failure', query_cancellation: 'Query cancellation',
    generation_abstention: 'Generation abstention', initial_admission_rejection: 'Initial admission rejection',
  };
  return <dl className="dm-analytics-rates">{data.rates.filter(row => metrics.includes(row.metric)).map(row =>
    <div key={row.metric}>
      <dt>{labels[row.metric]}</dt>
      <dd>{row.status === 'available' && row.fraction ? formatRate(row.fraction) : stateLabels[row.status]}</dd>
      {row.numerator && row.denominator && <dd className="dm-analytics-meta">
        {formatRange(row.numerator)} of {formatRange(row.denominator)} operations
      </dd>}
    </div>)}</dl>;
}

function Trend() {
  const [state, setState] = useState<'idle' | 'loading' | 'ready' | 'failure'>('idle');
  const [weeks, setWeeks] = useState<Weekly[]>([]);
  const current = useRef<AbortController>();
  useEffect(() => () => current.current?.abort(), []);

  async function load() {
    if (current.current) return;
    const work = new AbortController();
    current.current = work;
    setState('loading');
    const results = [];
    for (const preset of windows) {
      results.push(await readWeek(preset, work.signal));
      if (work.signal.aborted) return;
    }
    const distinct = distinctWeeks(results);
    setWeeks(distinct ?? []);
    setState(distinct?.length ? 'ready' : 'failure');
    current.current = undefined;
  }

  const rows = weeks.map(week => ({ date: week.week_start_utc, data: week.distributions.find(row => row.metric === 'query_elapsed') }));
  const maximum = Math.max(1, ...rows.map(row => row.data?.p50?.upper ?? row.data?.p50?.lower ?? 0));
  return <section className="dm-analytics-panel" aria-labelledby="dm-trend">
    <h2 id="dm-trend">Sealed weekly latency trend</h2>
    <p>Median query latency by distinct UTC week, shown as a supported interval.</p>
    {(state === 'idle' || state === 'failure') &&
      <button type="button" className="dm-button dm-quiet" onClick={() => void load()}>Load weekly trend</button>}
    {state === 'loading' && <p role="status">Loading sealed weeks…</p>}
    {state === 'failure' && <p role="status">A consistent set of sealed weeks is unavailable.</p>}
    {state === 'ready' && <table>
      <caption>Median end-to-end query time</caption>
      <thead><tr><th scope="col">Week starting (UTC)</th><th scope="col">Median interval</th></tr></thead>
      <tbody>{rows.map(({ date, data }) => <tr key={date}><th scope="row">{date}</th>
        <td>{data?.p50 ? formatRange(data.p50, ' ms') : stateLabels[data?.status ?? 'unavailable']}
          {data?.p50 && <Mark value={data.p50} maximum={maximum} />}
        </td></tr>)}</tbody>
    </table>}
  </section>;
}

function WeeklyPanel({ week }: { week: WindowPreset }) {
  const load = useCallback((signal: AbortSignal) => readWeek(week, signal), [week]);
  const { state, retry } = useData(load);
  if (state.kind !== 'ready') return <Status kind={state.kind} retry={retry} />;
  const data = state.data;
  if (data.storage !== 'available') return <StorageStatus storage={data.storage} retry={retry} />;
  return <>
    <p className="dm-analytics-meta">UTC week {data.week_start_utc} through {data.week_end_exclusive_utc} (end exclusive).
      {' '}Aggregation cutoff {data.aggregation_cutoff_utc}. Latency ranges have an exclusive upper bound. Small cohorts are withheld.</p>
    <OperationalCards data={data} />
    <div className="dm-analytics-card" aria-label="Query outcome rates">
      <Rates data={data} metrics={['query_completion', 'query_failure', 'query_cancellation']} />
    </div>
    <div className="dm-analytics-grid">
      <section className="dm-analytics-panel" aria-label="Retrieval performance">
        <h2>Retrieval performance</h2>
        <Measures data={data} metrics={['query_embed', 'query_retrieve', 'query_context', 'retrieved_evidence', 'prompt_evidence']} />
        <p>Operational omitted chunks and evidence retention are unsupported by the released aggregates.
          Controlled evidence retention appears in the benchmark results.</p>
      </section>
      <section className="dm-analytics-panel" aria-label="Generation and response performance">
        <h2>Generation and response performance</h2>
        <p>Generation and validation describe enabled generation. First SSE response and end-to-end query time combine response modes.</p>
        <Measures data={data} metrics={['query_generation', 'query_validation', 'provider_first_output', 'query_first_response',
          'query_elapsed', 'prompt_tokens', 'output_tokens']} />
        <Rates data={data} metrics={['generation_abstention']} />
      </section>
    </div>
    <section className="dm-analytics-panel" aria-label="Operational reliability">
      <h2>Operational reliability</h2>
      <p>Completion includes fresh completed turns and replay deliveries. Query rates use recorded terminal attempts.</p>
      <Rates data={data} metrics={['initial_admission_rejection']} />
      <Measures data={data} metrics={['admission_rejections', 'index_parse', 'index_chunk', 'index_embed', 'index_publish', 'index_elapsed']} />
      <p>A separate document-processing failure count is unsupported.</p>
    </section>
    <Trend />
  </>;
}

function score(metric: BenchmarkMetric) {
  if (metric.value === null || metric.status !== 'available') return 'Unavailable';
  return metric.unit === 'fraction' ? formatRate({ lower: metric.value, upper: metric.value })
    : formatRange({ lower: metric.value, upper: metric.value }, ' ms');
}

function metricLabel(metric: BenchmarkMetric) {
  if (metric.stratum === 6) return 'Real-model semantic correctness';
  const name = scoreLabels[metric.metric];
  if (metric.metric === 'retrieval_latency_ms') return `${name} · ${metric.stratum % 10 === 1 ? 'p50' : 'p95'}`;
  if (metric.stratum === 3) return name + ' · chunk micro';
  if (metric.stratum === 4) return name + ' · passages';
  if (metric.stratum === 5) return name + ' · labelled facts';
  return name;
}

function BenchmarkTable({ profile }: { profile: BenchmarkProfile }) {
  const copy = profileCopy[profile.profile];
  return <section className="dm-analytics-profile">
    <h3>{copy.title}</h3>
    <p>{profile.pipeline.toUpperCase()} · {profile.dataset_versions.join(', ')} · {profile.evaluator}</p>
    <p>{copy.provenance} {copy.config}</p>
    <div className="dm-analytics-scorecards">
      {profile.metrics.filter(row => row.k === 4 && row.stratum === 0 && row.split === 'held_out' && row.value !== null)
        .map(row => <div key={row.metric} className="dm-analytics-card">
          <h4>{metricLabel(row)}@4</h4><strong>{score(row)}</strong>
          <Mark value={{ lower: 0, upper: row.value! }} maximum={1} />
        </div>)}
    </div>
    <details className="dm-analytics-distribution">
      <summary>Result table</summary>
      <div className="dm-analytics-table" tabIndex={0} role="region" aria-label={`${copy.title} result table`}><table>
        <caption>{copy.title} controlled benchmark</caption>
        <thead><tr><th scope="col">Metric</th><th scope="col">Split</th><th scope="col">K</th>
          <th scope="col">Value</th><th scope="col">Denominator</th><th scope="col">Coverage</th></tr></thead>
        <tbody>{profile.metrics.map(row => <tr key={`${row.metric}:${row.split}:${row.k}:${row.stratum}`}>
          <th scope="row">{metricLabel(row)}</th><td>{splitLabels[row.split]}</td>
          <td>{row.k || (row.metric === 'retrieval_latency_ms' ? Math.floor(row.stratum / 10) : '—')}</td>
          <td>{score(row)}</td><td>{row.denominator}</td><td>{row.coverage === null ? 'Unavailable'
            : formatRate({ lower: row.coverage, upper: row.coverage })}</td>
        </tr>)}</tbody>
      </table></div>
    </details>
  </section>;
}

function Comparison({ profiles }: { profiles: BenchmarkProfile[] }) {
  const current = profiles.filter(profile => profile.pipeline === 'v1');
  const future = profiles.filter(profile => profile.pipeline === 'v2');
  const matched = current.flatMap(left => future.flatMap(right => left.metrics.flatMap(a =>
    right.metrics.filter(b => a.status === 'available' && b.status === 'available' && compatible(left, a, right, b))
      .map(b => ({ a, b, profile: left.profile })))));
  return <section className="dm-analytics-panel" aria-label="Research comparison">
    <h2>V1 versus V2</h2>
    <div className="dm-analytics-grid">
      <div className="dm-analytics-card"><h3>V1 · Active retrieval pipeline</h3>
        <p>Traditional dense retrieval with MiniLM embeddings and Chroma. Production Top-K = 4.</p></div>
      <div className="dm-analytics-card"><h3>V2</h3><p>{!future.length ? 'No measured results available.' :
        matched.length ? 'Compatible controlled results below.' : 'Available experiments use incompatible evaluation configurations.'}</p></div>
    </div>
    <p>Different datasets, evaluators, splits, cutoffs or denominators are incompatible for a direct comparison.</p>
    {matched.length > 0 && <div className="dm-analytics-table" tabIndex={0} role="region" aria-label="Comparable benchmark table"><table>
      <caption>Compatible experiment results</caption>
      <thead><tr><th scope="col">Metric and split</th><th scope="col">V1</th><th scope="col">V2</th></tr></thead>
      <tbody>{matched.map(({ a, b, profile }) => <tr key={`${profile}:${a.metric}:${a.split}:${a.k}:${a.stratum}`}>
        <th scope="row">{metricLabel(a)} · {splitLabels[a.split]}{a.k ? ` · K = ${a.k}` : ''}</th>
        <td>{score(a)}</td><td>{score(b)}</td>
      </tr>)}</tbody>
    </table></div>}
  </section>;
}

export default function AnalyticsPage() {
  const [week, setWeek] = useState<WindowPreset>('latest');
  const heading = useRef<HTMLHeadingElement>(null);
  const { state, retry } = useData(readBenchmarks);
  const profiles = state.kind === 'ready' ? state.data.profiles : [];
  useEffect(() => heading.current?.focus(), []);
  return <div className="dm-app">
    <a href="#research-main" className="dm-skip">Skip to research</a>
    <header className="dm-header">
      <Link className="dm-brand" to="/"><span><Layers aria-hidden="true" /></span>DocMind</Link>
      <Link className="dm-button dm-quiet" to="/"><ArrowLeft aria-hidden="true" /> Back to workspace</Link>
    </header>
    <main id="research-main" tabIndex={-1} className="dm-analytics">
      <div className="dm-analytics-intro">
        <span className="dm-tile"><ChartNoAxesColumnIncreasing aria-hidden="true" /></span>
        <h1 ref={heading} tabIndex={-1}>Research analytics</h1>
        <p>Sealed operational aggregates and controlled retrieval experiments.</p>
      </div>
      <section className="dm-analytics-section" aria-labelledby="dm-overview">
        <div className="dm-analytics-heading">
          <h2 id="dm-overview">Operational overview</h2>
          <label>Reporting window
            <select value={week} onChange={event => {
              const preset = windows.find(item => item === event.target.value);
              if (preset) setWeek(preset);
            }}>
              {windows.map(preset => <option value={preset} key={preset}>{windowLabels[preset]}</option>)}
            </select>
          </label>
        </div>
        <div className="dm-analytics-grid">
          <div className="dm-analytics-card"><h3>Active retrieval pipeline</h3><strong>V1</strong></div>
          <div className="dm-analytics-card"><h3>Approved experiment profiles</h3>
            <strong>{state.kind === 'ready' && ['empty', 'available'].includes(state.data.storage) ? profiles.length
              : state.kind === 'loading' ? 'Loading…' : 'Unavailable'}</strong>
          </div>
        </div>
        <WeeklyPanel key={week} week={week} />
      </section>
      <section className="dm-analytics-panel" aria-label="Controlled research experiments">
        <h2>Controlled research experiments</h2>
        <p>Results come from approved fixtures. Real-model answer quality remains unverified.</p>
        {state.kind !== 'ready' ? <Status kind={state.kind} retry={retry} /> : (
          <StorageStatus storage={state.data.storage} retry={retry} />
        )}
        {profiles.map(profile => <BenchmarkTable profile={profile} key={`${profile.pipeline}:${profile.profile}`} />)}
      </section>
      <Comparison profiles={profiles} />
    </main>
  </div>;
}
