import { DocumentRequestError, type DocumentView } from './document-api';

export const MIB = 1024 * 1024;
export const DEFAULT_FILES = 8;
export const DEFAULT_PDF_BYTES = 100 * MIB;
const MAX_FILE_BYTES = 50 * MIB;
const MAX_BATCH_FILES = 5;
const MAX_SCOPE_DOCUMENTS = 16;
const MAX_SCOPE_CHUNKS = 16_384;

export function fileIssue(file: File) {
  if (!/\.pdf$/i.test(file.name) || file.size === 0) return 'Choose a nonempty PDF file.';
  if (file.size > MAX_FILE_BYTES) return 'This PDF exceeds 50 MiB.';
  return undefined;
}

export function uploadBatches(files: File[]) {
  const batches: File[][] = [];
  let batch: File[] = [];
  let bytes = 0;
  for (const file of files) {
    if (batch.length === MAX_BATCH_FILES || bytes + file.size > DEFAULT_PDF_BYTES) {
      batches.push(batch);
      batch = [];
      bytes = 0;
    }
    batch.push(file);
    bytes += file.size;
  }
  if (batch.length) batches.push(batch);
  return batches;
}

export function eligibleScope(ids: string[], rows: DocumentView[]) {
  const ready = new Map(rows.filter(row => row.status === 'ready' && row.page_count > 0 && row.chunk_count > 0)
    .map(row => [row.id, row.chunk_count]));
  const eligible = ids.filter(id => ready.has(id));
  const chunks = eligible.reduce((total, id) => total + (ready.get(id) ?? 0), 0);
  return {
    ids: eligible,
    withinLimits: eligible.length <= MAX_SCOPE_DOCUMENTS && chunks <= MAX_SCOPE_CHUNKS,
    usable: eligible.length > 0 && eligible.length === ids.length &&
      eligible.length <= MAX_SCOPE_DOCUMENTS && chunks <= MAX_SCOPE_CHUNKS,
  };
}

export function publishedUsage(rows: DocumentView[]) {
  const published = rows.filter(row => row.file_size > 0 && row.status !== 'uploading' && row.status !== 'deleting');
  return {
    files: published.length,
    bytes: published.reduce((bytes, row) => bytes + row.file_size, 0),
  };
}

export function fileSize(bytes: number) {
  return bytes < MIB ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / MIB).toFixed(1)} MiB`;
}

const MESSAGES: Record<string, string> = {
  session_document_quota: 'The session has reached its PDF count limit. Delete a PDF before adding another.',
  session_pdf_bytes_quota: 'The session has reached its total PDF payload limit.',
  session_text_quota: 'The session has reached its extracted-text limit.',
  session_chunk_quota: 'The session has reached its searchable chunk limit.',
  session_vector_quota: 'The session has reached its indexed-vector limit.',
  pdf_cleanup_pending: 'The PDF has been withdrawn. Cleanup can be retried.',
  scope_changed: 'The saved selection changed. Review the current selection and try again.',
  scope_ambiguous: 'More than one saved workspace was found. The selection cannot be restored safely.',
  scope_lock: 'This browser cannot coordinate selection writes across tabs.',
  conversation_capacity: 'The session has reached its saved workspace limit.',
  upload_size: 'This upload exceeds the server’s size limit.',
  upload_file_type: 'The server could not accept this file as a PDF.',
  pdf_page_limit: 'The PDF has too many pages.',
  pdf_page_text_limit: 'A page exceeds the extracted-text limit.',
  pdf_total_text_limit: 'The PDF exceeds the total extracted-text limit.',
  pdf_chunk_limit: 'The PDF exceeds the searchable chunk limit.',
};

export function explainFailure(error: unknown, fallback: string) {
  if (!(error instanceof DocumentRequestError)) return fallback;
  const known = Object.prototype.hasOwnProperty.call(MESSAGES, error.code) ? MESSAGES[error.code] : undefined;
  if (known) return known;
  if (error.status === 413) return 'The upload exceeds the server’s size limit.';
  if (error.status === 415) return 'The server could not accept this file as a PDF.';
  if (error.status === 404) return 'This operation is unavailable for the current workspace.';
  if ([409, 429, 503].includes(error.status)) {
    return error.retryAfter !== undefined
      ? `Resource is busy. Try again in ${error.retryAfter} seconds.`
      : 'Resource is busy or temporarily unavailable. Check its status before retrying.';
  }
  if (error.status === 403) return 'The request was not authorized. Refresh the workspace before trying again.';
  return fallback;
}
