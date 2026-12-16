import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { SessionController } from '../session/session-controller';
import { createDocumentApi, DocumentRequestError, type DocumentSelection, type DocumentView } from './document-api';
import { DEFAULT_FILES, eligibleScope, explainFailure, fileIssue, uploadBatches } from './document-model';

type Job = { kind: 'upload' | 'index' | 'delete' | 'selection'; id?: string; checking?: boolean };
type Banner = { text: string; error?: boolean };
type Data = { rows: DocumentView[]; selection: DocumentSelection | null; scopeIssue?: string };
type Load = 'loading' | 'ready' | 'unavailable' | 'error';

const empty: Data = { rows: [], selection: null };
const POLL_MS = 15_000;

export function useDocuments(controller: SessionController, workspace: number, conversationId?: string) {
  const scope = useMemo(() => controller.resourceScope(workspace), [controller, workspace]);
  const api = useMemo(() => createDocumentApi(scope), [scope]);
  const [data, setData] = useState<Data>(empty);
  const [load, setLoad] = useState<Load>('loading');
  const [refreshing, setRefreshing] = useState(false);
  const [job, setJob] = useState<Job>();
  const [messages, setMessages] = useState<Banner[]>([]);
  const [progress, setProgress] = useState<{ batch: number; batches: number; loaded: number; total: number | null }>();
  const lifetime = useRef<AbortController>();
  const running = useRef<AbortController>();
  const channel = useRef<BroadcastChannel>();
  const refreshAfter = useRef(false);

  const reconcile = useCallback(async (signal: AbortSignal) => {
    try {
      const rows = await api.list(signal);
      let selection: DocumentSelection | null = null;
      let scopeIssue: string | undefined;
      try {
        selection = await api.readSelection(conversationId, signal);
      } catch (error) {
        scopeIssue = explainFailure(error, 'The saved selection is temporarily unavailable.');
      }
      if (signal.aborted || !(await scope.confirm()) || signal.aborted) return false;
      setData({ rows, selection, scopeIssue });
      setLoad('ready');
      return true;
    } catch (error) {
      if (signal.aborted || !scope.current()) return false;
      setLoad(error instanceof DocumentRequestError && error.status === 404 ? 'unavailable' : 'error');
      setData(empty);
      return false;
    }
  }, [api, conversationId, scope]);

  const refresh = useCallback(async (): Promise<void> => {
    const lifecycle = lifetime.current;
    if (!lifecycle || lifecycle.signal.aborted) return;
    if (running.current) {
      refreshAfter.current = true;
      return;
    }
    const task = new AbortController();
    running.current = task;
    setRefreshing(true);
    try {
      await reconcile(AbortSignal.any([lifecycle.signal, task.signal]));
    } finally {
      if (!lifecycle.signal.aborted) {
        running.current = undefined;
        setRefreshing(false);
        if (refreshAfter.current) {
          refreshAfter.current = false;
          void refresh();
        }
      }
    }
  }, [reconcile]);

  useEffect(() => {
    const lifecycle = new AbortController();
    lifetime.current = lifecycle;
    running.current = undefined;
    refreshAfter.current = false;
    const passive = () => {
      if (document.visibilityState === 'visible') void refresh();
    };
    if (typeof BroadcastChannel === 'function') {
      channel.current = new BroadcastChannel('docmind-documents-v1');
      channel.current.onmessage = ({ data }) => {
        if (data === 'refresh') passive();
      };
    }
    void refresh();
    const interval = window.setInterval(passive, POLL_MS);
    window.addEventListener('focus', passive);
    document.addEventListener('visibilitychange', passive);
    return () => {
      lifecycle.abort();
      clearInterval(interval);
      window.removeEventListener('focus', passive);
      document.removeEventListener('visibilitychange', passive);
      channel.current?.close();
      channel.current = undefined;
    };
  }, [refresh]);

  async function mutate(operation: Job, work: (signal: AbortSignal, current: () => boolean) => Promise<Banner[]>) {
    const lifecycle = lifetime.current;
    if (!lifecycle || lifecycle.signal.aborted || running.current || !scope.current() || load !== 'ready') return;
    const task = new AbortController();
    running.current = task;
    const live = () => !lifecycle.signal.aborted && scope.current();
    const signal = AbortSignal.any([lifecycle.signal, task.signal]);
    setJob(operation);
    setMessages([]);
    try {
      const result = await work(signal, live);
      if (live()) setMessages(result);
    } catch (error) {
      if (live()) {
        const copy = operation.kind === 'upload'
          ? 'Upload outcome unknown. Review the refreshed list before choosing files to retry.'
          : 'The operation could not be confirmed. Check the refreshed workspace before retrying.';
        setMessages([{ text: explainFailure(error, copy), error: true }]);
      }
    } finally {
      if (live()) {
        setJob({ ...operation, checking: true });
        setProgress(undefined);
        await reconcile(lifecycle.signal);
        if (live()) {
          running.current = undefined;
          setJob(undefined);
          channel.current?.postMessage('refresh');
          if (refreshAfter.current) {
            refreshAfter.current = false;
            void refresh();
          }
        }
      }
    }
  }

  async function upload(files: File[]) {
    if (running.current) return;
    if (files.length > DEFAULT_FILES) {
      setMessages([{ text: `Choose up to ${DEFAULT_FILES} PDFs at a time.`, error: true }]);
      return;
    }
    const notices: Banner[] = [];
    const valid = files.filter(file => {
      const issue = fileIssue(file);
      if (issue) notices.push({ text: `${file.name}: ${issue}`, error: true });
      return !issue;
    });
    if (!valid.length) {
      setMessages(notices);
      return;
    }
    const batches = uploadBatches(valid);
    await mutate({ kind: 'upload' }, async (signal, live) => {
      for (const [index, batch] of batches.entries()) {
        if (live()) setProgress({ batch: index + 1, batches: batches.length, loaded: 0, total: null });
        try {
          const result = await api.upload(batch, signal, (loaded, total) => {
            if (live() && !signal.aborted) setProgress({ batch: index + 1, batches: batches.length, loaded, total });
          });
          result.forEach((item, offset) => {
            if (item.error) notices.push({
              text: `${batch[offset].name}: ${explainFailure(new DocumentRequestError(0, item.error), 'The server rejected this PDF.')}`,
              error: true,
            });
            else notices.push({ text: `${item.document?.filename} received.` });
          });
        } catch (error) {
          notices.push({ text: explainFailure(error,
            'Upload outcome unknown. Review the refreshed list before choosing files to retry.'), error: true });
          break;
        }
      }
      return notices;
    });
  }

  const ids = data.selection?.ids ?? [];
  const effective = eligibleScope(ids, data.rows);
  const saveSelection = (next: string[]) => {
    const proposed = eligibleScope(next, data.rows);
    const narrowing = next.length < ids.length && next.every(id => ids.includes(id));
    if (!data.selection || proposed.ids.length !== next.length || (!narrowing && !proposed.withinLimits)) return;
    const previous = data.selection;
    void mutate({ kind: 'selection' }, async signal => {
      await api.saveSelection(previous, next, conversationId, signal);
      return [];
    });
  };

  return {
    ...data, load, refreshing, job, messages, progress, effective, refresh, upload, saveSelection,
    cancel: () => running.current?.abort(),
    index: (row: DocumentView) => mutate({ kind: 'index', id: row.id }, async signal => {
      await api.index(row.id, signal);
      return [];
    }),
    remove: (row: DocumentView) => mutate({ kind: 'delete', id: row.id }, async signal => {
      await api.remove(row.id, signal);
      return [{ text: `${row.filename} was withdrawn and cleanup was confirmed.` }];
    }),
  };
}

export type DocumentsWorkspace = ReturnType<typeof useDocuments>;
