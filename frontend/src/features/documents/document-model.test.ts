import { describe, expect, it } from 'vitest';
import { DocumentRequestError, type DocumentView } from './document-api';
import { eligibleScope, explainFailure, fileIssue, MIB, publishedUsage, uploadBatches } from './document-model';

const fakeFile = (name: string, size: number) => ({ name, size }) as File;
const row = (id: string, status: DocumentView['status'], chunk_count = 3): DocumentView => ({
  id, status, chunk_count, file_size: MIB, page_count: 1, filename: 'sample.pdf', created_at: 0, updated_at: 0,
});

describe('document workspace boundaries', () => {
  it('applies preliminary PDF and exact size checks', () => {
    expect(fileIssue(fakeFile('report.PDF', 50 * MIB))).toBeUndefined();
    expect(fileIssue(fakeFile('report.pdf', 50 * MIB + 1))).toMatch(/50 MiB/);
    expect(fileIssue(fakeFile('report.pdf', 0))).toMatch(/nonempty/);
    expect(fileIssue(fakeFile('report.txt', 12))).toMatch(/PDF/);
  });

  it('keeps multipart boundaries and upload order', () => {
    const files = [50, 50, 1, 1, 1, 1, 1, 1].map((size, i) => fakeFile(`${i}.pdf`, size * MIB));
    const batches = uploadBatches(files);
    expect(batches.map(batch => batch.length)).toEqual([2, 5, 1]);
    expect(batches.flat()).toEqual(files);
  });

  it('holds ordered selection closed on missing, incompatible or unfinished rows', () => {
    const rows = [row('a', 'ready'), row('b', 'processing'), row('c', 'ready', 0), row('d', 'ready')];
    expect(eligibleScope(['d', 'missing', 'b', 'a', 'c'], rows)).toEqual({
      ids: ['d', 'a'], withinLimits: true, usable: false,
    });
    expect(eligibleScope(['d', 'a'], rows)).toEqual({ ids: ['d', 'a'], withinLimits: true, usable: true });
    expect(eligibleScope([], rows).usable).toBe(false);
  });

  it('enforces the document and chunk boundaries separately', () => {
    const rows = Array.from({ length: 17 }, (_, i) => row(String(i), 'ready', 1024));
    expect(eligibleScope(rows.slice(0, 16).map(row => row.id), rows).usable).toBe(true);
    expect(eligibleScope(rows.map(row => row.id), rows).withinLimits).toBe(false);
    expect(eligibleScope(['a'], [row('a', 'ready', 16_385)]).withinLimits).toBe(false);
  });

  it('reports finalized logical payload and excludes pending rows and tombstones', () => {
    expect(publishedUsage([row('pending', 'uploading'), row('removed', 'deleting'),
      row('stored', 'processing'), row('ready', 'ready')])).toEqual({ files: 2, bytes: 2 * MIB });
  });

  it('only renders known resource messages and bounded retry guidance', () => {
    expect(explainFailure(new DocumentRequestError(409, 'session_pdf_bytes_quota'), 'fallback')).toMatch(/PDF payload limit/);
    expect(explainFailure(new DocumentRequestError(503, 'private debug', 2), 'fallback')).toMatch(/2 seconds/);
    expect(explainFailure(new DocumentRequestError(422, 'private debug'), 'fallback')).toBe('fallback');
    expect(explainFailure(new DocumentRequestError(422, 'constructor'), 'fallback')).toBe('fallback');
  });
});
