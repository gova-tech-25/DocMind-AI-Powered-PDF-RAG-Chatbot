import { useSyncExternalStore } from 'react';
import { Timer } from 'lucide-react';
import type { MetricsCache } from './metrics-cache';
import type { MetricsTarget, QueryMetrics } from './query-metrics-api';
import './query-metrics.css';

const numbers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const stages = [
  ['Query embedding', 'embed_ms'],
  ['Vector retrieval', 'retrieval_ms'],
  ['Context preparation', 'context_ms'],
  ['Generation', 'generation_ms'],
  ['Response validation', 'validation_ms'],
] as const;
const outcomes = { complete: 'Completed', cancelled: 'Cancelled', failed: 'Failed', rejected: 'Rejected' };
const delivery = { complete: 'Completed', disconnect: 'Disconnected', send_failure: 'Send failed' };
const tokenMethods = { estimated: 'Estimated', exact_local: 'Exact, local', exact_provider: 'Exact, provider' };
const answerStatuses = { answered: 'Answered', partial: 'Partial answer', conflicting: 'Conflicting evidence',
  ambiguous: 'Clarification needed', insufficient_evidence: 'Insufficient evidence' };

function ms(value: number | null | undefined) {
  if (value == null) return 'Unavailable';
  return value > 0 && value < 0.01 ? '<0.01 ms' : `${numbers.format(value)} ms`;
}

function count(value: number | null | undefined) {
  return value == null ? 'Unavailable' : numbers.format(value);
}

function tokenCount(value: QueryMetrics['prompt_tokens']) {
  return value == null ? 'Unavailable' : `${count(value.count)} · ${tokenMethods[value.method]}`;
}

function Values({ metrics }: { metrics: QueryMetrics }) {
  const longest = Math.max(0, ...stages.map(([, key]) => metrics[key] ?? 0));
  const omitted = metrics.evidence_retrieved != null && metrics.evidence_in_prompt != null
    ? metrics.evidence_retrieved - metrics.evidence_in_prompt : null;
  return (
    <>
      <dl className="dm-metric-values dm-metric-summary">
        <div><dt>Response mode</dt><dd>{metrics.mode === 'retrieval' ? 'Retrieval only' : 'Validated generation'}</dd></div>
        <div><dt>Query outcome</dt><dd>{outcomes[metrics.status]}</dd></div>
        {metrics.answer_status && <div><dt>Answer outcome</dt><dd>{answerStatuses[metrics.answer_status]}</dd></div>}
        <div><dt>Response delivery</dt><dd>{metrics.delivery ? delivery[metrics.delivery] : 'Unavailable'}</dd></div>
        <div><dt>End to end</dt><dd>{ms(metrics.end_to_end_ms)}</dd></div>
      </dl>
      <section className="dm-metric-section" aria-label="Stage timings">
        <h4>Stage timings</h4>
        <p>Bars compare measured stages. Stages can overlap and should not be added together.</p>
        <dl className="dm-metric-values">
          {stages.map(([label, key]) => {
            const value = metrics[key];
            return <div key={key}>
              <dt>{label}</dt><dd>{ms(value)}</dd>
              {value != null && longest > 0 && <span className="dm-metric-track" aria-hidden="true">
                <span style={{ width: `${100 * value / longest}%` }} />
              </span>}
            </div>;
          })}
        </dl>
      </section>
      <div className="dm-metric-columns">
        <section className="dm-metric-section" aria-label="First output">
          <h4>First output</h4>
          <dl className="dm-metric-values">
            <div><dt>Provider first output</dt><dd>{ms(metrics.provider_first_output_ms)}</dd></div>
            <div><dt>First SSE response</dt><dd>{ms(metrics.first_response_ms)}</dd></div>
            {metrics.provider_delivery && <div><dt>Provider delivery</dt>
              <dd>{metrics.provider_delivery === 'native' ? 'Native chunks, buffered by DocMind' : 'Buffered'}</dd>
            </div>}
          </dl>
          <p>The first SSE response is measured on the server. It excludes browser rendering.</p>
        </section>
        <section className="dm-metric-section" aria-label="Evidence and tokens">
          <h4>Evidence and tokens</h4>
          <dl className="dm-metric-values">
            <div><dt>Retrieved passages</dt><dd>{count(metrics.evidence_retrieved)}</dd></div>
            <div><dt>Included in prompt</dt><dd>{count(metrics.evidence_in_prompt)}</dd></div>
            <div><dt>Omitted from prompt</dt><dd>{count(omitted)}</dd></div>
            <div><dt>Input tokens</dt><dd>{tokenCount(metrics.prompt_tokens)}</dd></div>
            <div><dt>Output tokens</dt><dd>{tokenCount(metrics.output_tokens)}</dd></div>
          </dl>
        </section>
      </div>
    </>
  );
}

export function QueryMetricsPanel({ cache, target }: { cache: MetricsCache; target?: MetricsTarget }) {
  const state = useSyncExternalStore(cache.subscribe, () => target ? cache.get(target) : undefined);
  return (
    <details className="dm-query-metrics" onToggle={event => {
      if (event.currentTarget.open && target) void cache.load(target);
    }}>
      <summary><Timer aria-hidden="true" /> Query performance</summary>
      <div className="dm-metric-body" aria-busy={state?.kind === 'loading'}>
        {state?.kind === 'ready' ? <Values metrics={state.metrics} /> : (
          <>
            <p role="status">{!target || state?.kind === 'unsupported'
              ? 'Performance measurements are unsupported for this response.'
              : state?.kind === 'unavailable' ? 'Temporary performance measurements are unavailable for this request.'
              : state?.kind === 'error' ? 'Performance measurements could not be loaded.'
              : state?.kind === 'busy' ? 'Other performance requests are still loading.'
              : state?.kind === 'loading' ? 'Loading performance measurements…'
              : 'Performance measurements are not loaded.'}</p>
            {target && !state && <button type="button" className="dm-button dm-quiet"
              onClick={() => void cache.load(target)}>Load metrics</button>}
            {target && (state?.kind === 'error' || state?.kind === 'unavailable' || state?.kind === 'busy') &&
              <button type="button" className="dm-button dm-quiet" onClick={() => void cache.load(target, true)}>
                Check metrics again
              </button>}
          </>
        )}
      </div>
    </details>
  );
}
