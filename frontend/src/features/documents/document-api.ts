import { z } from 'zod';
import type { SessionController } from '../session/session-controller';

const DOCUMENTS = '/api/v1/session/documents';
const CONVERSATIONS = '/api/v1/session/conversations';
export const chatId = z.string().regex(/^chat_[a-f0-9]{32}$/);
const docId = z.string().regex(/^doc_[a-f0-9]{32}$/);
const count = z.number().int().nonnegative();
const documentView = z.object({
  id: docId, filename: z.string().min(1).max(255), file_size: count,
  status: z.enum(['uploading', 'processing', 'ready', 'error', 'deleting']),
  page_count: count, chunk_count: count, created_at: count, updated_at: count,
});
const batchItem = z.object({ document: documentView.nullable(), error: z.string().nullable() }).refine(
  item => Boolean(item.document) !== Boolean(item.error),
);
const conversation = z.object({ id: chatId, title: z.string().max(255) });
const selection = z.object({ document_ids: z.array(docId).max(100).refine(ids => new Set(ids).size === ids.length) });
const draftTitle = 'Document workspace';
const PAGE_SIZE = 100;

export type DocumentView = z.infer<typeof documentView>;
export type UploadOutcome = z.infer<typeof batchItem>;
export type DocumentSelection = { id: string | null; ids: string[] };
export type ResourceScope = ReturnType<SessionController['resourceScope']>;

export class DocumentRequestError extends Error {
  constructor(readonly status: number, readonly code = '', readonly retryAfter?: number) {
    super('Document request failed');
  }
}

function requestError(status: number, data: unknown, retry: string | null) {
  const envelope = z.object({ detail: z.object({ code: z.string().max(64) }) }).safeParse(data);
  return new DocumentRequestError(status, envelope.success ? envelope.data.detail.code : '',
    retry && /^\d{1,5}$/.test(retry) ? Number(retry) : undefined);
}

export function createDocumentApi(scope: ResourceScope) {
  function check(signal: AbortSignal) {
    if (signal.aborted || !scope.current()) throw new DOMException('Workspace changed', 'AbortError');
  }

  async function request<T>(url: string, schema: z.ZodType<T>, signal: AbortSignal, method = 'GET', data?: unknown) {
    check(signal);
    const deadline = AbortSignal.timeout(url.endsWith('/index') ? 120_000 : 10_000);
    const headers = new Headers(method === 'GET' ? undefined : scope.writeHeaders());
    if (data !== undefined) headers.set('Content-Type', 'application/json');
    try {
      const response = await fetch(url, {
        method, headers, body: data === undefined ? undefined : JSON.stringify(data), credentials: 'same-origin',
        cache: 'no-store', redirect: 'error', signal: AbortSignal.any([signal, deadline]),
      });
      check(signal);
      if (response.status === 401) scope.invalidate();
      const payload = response.status === 204 ? null : await response.json().catch(() => null);
      if (!response.ok) throw requestError(response.status, payload, response.headers.get('Retry-After'));
      const parsed = schema.safeParse(payload);
      if (!parsed.success) throw new DocumentRequestError(0, 'invalid_response');
      check(signal);
      return parsed.data;
    } catch (error) {
      if (error instanceof DocumentRequestError || signal.aborted || !scope.current()) throw error;
      throw new DocumentRequestError(0);
    }
  }

  async function list(signal: AbortSignal): Promise<DocumentView[]> {
    const rows: DocumentView[] = [];
    const ids = new Set<string>();
    let after = '';
    for (let page = 0; page < 3; page++) {
      const result = await request(`${DOCUMENTS}?limit=${PAGE_SIZE}${after ? `&after=${after}` : ''}`,
        z.array(documentView).max(PAGE_SIZE), signal);
      for (const row of result) {
        if (ids.has(row.id) || row.id <= after) throw new DocumentRequestError(0, 'invalid_response');
        ids.add(row.id);
        rows.push(row);
      }
      if (result.length < PAGE_SIZE) return rows;
      after = result[result.length - 1].id;
    }
    throw new DocumentRequestError(0, 'invalid_response');
  }

  async function findDraft(signal: AbortSignal) {
    let after: string | null = null;
    let match: string | null = null;
    for (let page = 0; page < 11; page++) {
      const result: { items: z.infer<typeof conversation>[]; next_after: string | null } =
        await request(`${CONVERSATIONS}?limit=${PAGE_SIZE}${after ? `&after=${after}` : ''}`,
          z.object({ items: z.array(conversation).max(PAGE_SIZE), next_after: chatId.nullable() }), signal);
      for (const item of result.items) {
        if (item.title !== draftTitle) continue;
        if (match) throw new DocumentRequestError(409, 'scope_ambiguous');
        match = item.id;
      }
      if (result.next_after === null) return match;
      if (after && result.next_after <= after) break;
      after = result.next_after;
    }
    throw new DocumentRequestError(0, 'invalid_response');
  }

  async function readSelection(id: string | undefined, signal: AbortSignal): Promise<DocumentSelection> {
    const parsed = chatId.safeParse(id);
    if (id !== undefined && !parsed.success) throw new DocumentRequestError(404, 'scope_unavailable');
    const target = parsed.data ?? await findDraft(signal);
    if (!target) return { id: null, ids: [] };
    const result = await request(`${CONVERSATIONS}/${target}/documents`, selection, signal);
    return { id: target, ids: result.document_ids };
  }

  async function saveSelection(previous: DocumentSelection, ids: string[], conversationId: string | undefined, signal: AbortSignal) {
    async function save() {
      const latest = await readSelection(conversationId, signal);
      if (latest.id !== previous.id || latest.ids.join() !== previous.ids.join()) {
        throw new DocumentRequestError(409, 'scope_changed');
      }
      const id = latest.id ?? (await request(CONVERSATIONS, conversation, signal, 'POST', { title: draftTitle })).id;
      const result = await request(`${CONVERSATIONS}/${id}/documents`, selection, signal, 'PUT', { document_ids: ids });
      if (result.document_ids.join() !== ids.join()) throw new DocumentRequestError(409, 'scope_changed');
    }
    // The API replaces the entire ordered scope. Compare under a tab lock before writing.
    // A missing coordination primitive leaves selection read-only.
    if (!navigator.locks) throw new DocumentRequestError(409, 'scope_lock');
    await navigator.locks.request('docmind-document-selection-v1',
      { signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]) }, save);
  }

  function upload(files: File[], signal: AbortSignal, progress: (loaded: number, total: number | null) => void) {
    return new Promise<UploadOutcome[]>((resolve, reject) => {
      check(signal);
      const multiple = files.length > 1;
      const form = new FormData();
      files.forEach(file => form.append(multiple ? 'files' : 'file', file));
      const xhr = new XMLHttpRequest();
      xhr.open('POST', `${DOCUMENTS}/${multiple ? 'upload-multi' : 'upload'}`);
      xhr.timeout = 125_000;
      xhr.responseType = 'json';
      new Headers(scope.writeHeaders()).forEach((value, name) => xhr.setRequestHeader(name, value));
      const stop = () => xhr.abort();
      signal.addEventListener('abort', stop, { once: true });
      xhr.onloadend = () => signal.removeEventListener('abort', stop);
      xhr.upload.onprogress = event => progress(event.loaded, event.lengthComputable ? event.total : null);
      xhr.onabort = () => reject(new DOMException('Upload interrupted', 'AbortError'));
      xhr.ontimeout = xhr.onerror = () => reject(new DocumentRequestError(0));
      xhr.onload = () => {
        if (signal.aborted || !scope.current()) {
          reject(new DOMException('Workspace changed', 'AbortError'));
          return;
        }
        if (xhr.status === 401) scope.invalidate();
        if (xhr.status < 200 || xhr.status >= 300) {
          reject(requestError(xhr.status, xhr.response, xhr.getResponseHeader('Retry-After')));
          return;
        }
        const result = (multiple ? z.array(batchItem).length(files.length) : documentView).safeParse(xhr.response);
        if (!result.success) reject(new DocumentRequestError(0, 'invalid_response'));
        else resolve(Array.isArray(result.data) ? result.data : [{ document: result.data, error: null }]);
      };
      xhr.send(form);
    });
  }

  return {
    list, readSelection, saveSelection, upload,
    index: (id: string, signal: AbortSignal) => request(`${DOCUMENTS}/${docId.parse(id)}/index`, documentView, signal, 'POST'),
    remove: (id: string, signal: AbortSignal) => request(`${DOCUMENTS}/${docId.parse(id)}`, z.null(), signal, 'DELETE'),
  };
}

export const documentAttachment = (id: string) => `${DOCUMENTS}/${docId.parse(id)}/content`;
