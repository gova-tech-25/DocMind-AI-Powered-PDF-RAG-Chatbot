import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { SessionController } from '../session/session-controller';
import { ChatFailure, createChatApi, explainChatFailure, needsScopeReview } from './chat-api';
import type { ChatMessage, QueryAttempt, QueryScope, ResponseMode } from './chat-protocol';

const MAX_VISIBLE_MESSAGES = 200;
const idsMatch = (left: string[], right: string[]) => left.length === right.length &&
  left.every((id, position) => id === right[position]);

function mergeHistory(current: ChatMessage[], latest: ChatMessage[]) {
  const received = new Set(latest.map(item => item.id));
  return [...current.filter(item => !received.has(item.id)), ...latest].slice(-MAX_VISIBLE_MESSAGES);
}

export function useChat(controller: SessionController, workspace: number, conversation: string, selected: string[],
                        eligible: boolean, invalidateMetrics: (target: Pick<QueryAttempt, 'id' | 'mode'>) => void) {
  const scope = useMemo(() => controller.resourceScope(workspace), [controller, workspace]);
  const api = useMemo(() => createChatApi(scope, conversation), [scope, conversation]);
  const [history, setHistory] = useState<ChatMessage[]>([]);
  const [before, setBefore] = useState<number | null>();
  const [historyState, setHistoryState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [review, setReview] = useState<QueryScope>();
  const [scopeNotice, setScopeNotice] = useState('');
  const [notice, setNotice] = useState('');
  const [reviewing, setReviewing] = useState(false);
  const [pending, setPending] = useState<{ question: string; stage: string }>();
  const [retry, setRetry] = useState<QueryAttempt>();
  const [metricsAttempt, setMetricsAttempt] = useState<Pick<QueryAttempt, 'id' | 'mode'>>();
  const life = useRef<AbortController>();
  const operation = useRef<AbortController>();
  const read = useRef<AbortController>();
  const olderRead = useRef<AbortController>();
  const hasReviewed = useRef(false);
  const channel = useRef<BroadcastChannel>();
  const selection = useRef({ selected, eligible });
  selection.current = { selected, eligible };

  const live = useCallback((active: AbortController) => !active.signal.aborted && scope.current(), [scope]);

  const reload = useCallback(async (recoverId?: string, final = false) => {
    const active = life.current;
    if (!active || !live(active) || (operation.current && !final)) return false;
    read.current?.abort();
    const current = new AbortController();
    read.current = current;
    const signal = AbortSignal.any([active.signal, current.signal]);
    try {
      const data = await api.history(signal);
      if (signal.aborted || !(await scope.confirm()) || signal.aborted || !live(active)) return false;
      setHistory(previous => mergeHistory(previous, data.items));
      setBefore(previous => previous === undefined ? data.next_before :
        previous === null ? null : data.next_before === null ? null : Math.min(previous, data.next_before));
      setHistoryState('ready');
      const recovered = data.items.some(item => item.query_request_id === recoverId && recoverId);
      if (recovered) {
        setRetry(previous => previous?.id === recoverId ? undefined : previous);
      }
      return recovered;
    } catch (error) {
      if (live(active) && !signal.aborted) {
        setHistoryState('error');
        if (error instanceof ChatFailure && error.status === 404) {
          setHistory([]);
          setReview(undefined);
          setBefore(undefined);
        }
      }
      return false;
    }
  }, [api, live, scope]);

  const reviewScope = useCallback(async (initial = false) => {
    const active = life.current;
    if (!active || !live(active) || operation.current || (initial && hasReviewed.current)) return;
    if (!selection.current.eligible) {
      setScopeNotice('Select ready PDFs before asking a question.');
      return;
    }
    setReviewing(true);
    try {
      if (!(await scope.confirm()) || !live(active)) return;
      const next = await api.preflight(active.signal);
      if (!live(active)) return;
      if (!selection.current.eligible || !idsMatch(next.document_ids, selection.current.selected)) {
        setReview(undefined);
        setScopeNotice('The saved selection changed. Check the Documents view before reviewing it again.');
        return;
      }
      hasReviewed.current = true;
      setReview(next);
      setScopeNotice('');
    } catch (error) {
      if (live(active)) setScopeNotice(explainChatFailure(error));
    } finally {
      if (live(active)) setReviewing(false);
    }
  }, [api, live, scope]);

  useEffect(() => {
    const active = new AbortController();
    life.current = active;
    const refresh = () => { if (document.visibilityState === 'visible') void reload(); };
    if (typeof BroadcastChannel === 'function') {
      channel.current = new BroadcastChannel('docmind-conversations-v1');
      channel.current.onmessage = ({ data }) => { if (data === 'refresh') refresh(); };
    }
    void reload();
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      active.abort();
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', refresh);
      channel.current?.close();
      channel.current = undefined;
    };
  }, [reload]);

  const selectedKey = selected.join();
  useEffect(() => {
    void reviewScope(true);
  }, [eligible, selectedKey, reviewScope]);

  async function loadEarlier() {
    const active = life.current;
    if (!before || !active || !live(active) || olderRead.current || history.length >= MAX_VISIBLE_MESSAGES) return;
    const current = new AbortController();
    olderRead.current = current;
    const signal = AbortSignal.any([active.signal, current.signal]);
    try {
      const data = await api.history(signal, before);
      if (!(await scope.confirm()) || !live(active) || signal.aborted) return;
      if (data.next_before !== null && data.next_before >= before) throw new ChatFailure('invalid_cursor');
      setHistory(previous => {
        const ids = new Set(previous.map(message => message.id));
        return [...data.items.filter(message => !ids.has(message.id)), ...previous].slice(-MAX_VISIBLE_MESSAGES);
      });
      setBefore(data.next_before);
    } catch {
      if (live(active)) setNotice('Earlier messages could not be loaded. Try again.');
    } finally {
      olderRead.current = undefined;
    }
  }

  async function submit(question: string, mode: ResponseMode, replay?: QueryAttempt) {
    const active = life.current;
    const normalized = question.trim();
    if (!active || !live(active) || operation.current || reviewing ||
        !review || !eligible || !idsMatch(review.document_ids, selected) ||
        !normalized || [...normalized].length > 2000 || normalized.includes('\0') ||
        (mode === 'generation' && !review.generation_available)) return false;
    if (replay && replay.scope.revision !== review.revision) return false;
    const current = new AbortController();
    operation.current = current;
    read.current?.abort();
    olderRead.current?.abort();
    const signal = AbortSignal.any([active.signal, current.signal]);
    let attempt: QueryAttempt | undefined;
    let checkHistory = false;
    let completed = false;
    let started = false;
    let confirmedReplay = false;
    setPending({ question: normalized, stage: 'Checking selected PDFs' });
    setNotice('');
    try {
      if (!(await scope.confirm()) || !live(active)) return false;
      signal.throwIfAborted();
      const fresh = await api.preflight(signal);
      if (!selection.current.eligible || !idsMatch(fresh.document_ids, selection.current.selected) ||
          fresh.revision !== review.revision) throw new ChatFailure('selection_changed');
      attempt = replay ?? { id: crypto.randomUUID(), question: normalized, mode, scope: fresh };
      setRetry(undefined);
      setMetricsAttempt(undefined);
      signal.throwIfAborted();
      checkHistory = true;
      const result = await api.stream(attempt, signal, () => {
        started = true;
        if (live(active) && !signal.aborted) setPending({ question: normalized, stage: 'Processing question' });
      });
      confirmedReplay = result.kind === 'complete' && result.replayed;
      if (!live(active) || signal.aborted) return false;
      if (result.kind === 'error') throw new ChatFailure(result.code, 0, result.retryAfter);
      if (result.kind === 'cancelled') {
        setRetry(attempt);
        setNotice('The server reported cancellation. Checking for a saved turn.');
      } else {
        if (!(await scope.confirm()) || !live(active) || signal.aborted) return false;
        setHistory(previous => mergeHistory(previous, result.turn));
        completed = true;
        if (result.replayed) setNotice('Restored the previously saved response.');
      }
    } catch (error) {
      if (!live(active)) return false;
      if (needsScopeReview(error)) {
        setReview(undefined);
        setScopeNotice(explainChatFailure(error));
      }
      if (checkHistory && attempt && !(error instanceof ChatFailure && error.code === 'request_conflict')) {
        setRetry(attempt);
      }
      setNotice(current.signal.aborted
        ? checkHistory ? 'Stopped waiting. Checking whether a turn was saved.' : 'Stopped before the query was sent.'
        : explainChatFailure(error));
    } finally {
      if (live(active)) {
        if (checkHistory) {
          setPending({ question: '', stage: 'Checking saved conversation' });
          const recovered = await reload(attempt?.id, true);
          if (live(active)) {
            if (replay && started && !confirmedReplay) invalidateMetrics(replay);
            if (recovered && !completed) {
              setNotice('The turn was saved before the interruption and has been restored.');
              completed = true;
            }
            if (attempt && !completed) setMetricsAttempt({ id: attempt.id, mode: attempt.mode });
            channel.current?.postMessage('refresh');
          }
        }
        if (live(active)) {
          operation.current = undefined;
          setPending(undefined);
        }
      }
    }
    return completed;
  }

  const scopeReady = Boolean(review && eligible && idsMatch(review.document_ids, selected));
  return {
    history, historyState, notice, scopeNotice, reviewing, pending, retry, scopeReady, metricsAttempt,
    allowGeneration: scopeReady && review?.generation_available === true,
    canRetry: scopeReady && Boolean(retry && review?.revision === retry.scope.revision),
    hasEarlier: Boolean(before) && history.length < MAX_VISIBLE_MESSAGES,
    historyLimit: Boolean(before) && history.length >= MAX_VISIBLE_MESSAGES,
    loadEarlier, reviewScope, submit,
    stop: () => operation.current?.abort(),
    checkHistory: async () => {
      if (await reload(retry?.id)) setNotice('Found the saved response.');
    },
  };
}
