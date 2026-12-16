import { useEffect, useRef, useState, type DragEvent } from 'react';
import { Download, FileText, RefreshCw, Upload } from 'lucide-react';
import { Link, useLocation } from 'react-router-dom';
import { documentAttachment, type DocumentView } from './document-api';
import { DEFAULT_FILES, eligibleScope, fileSize, publishedUsage } from './document-model';
import type { DocumentsWorkspace } from './use-documents';
import './documents.css';

export function ScopeSummary({ workspace }: { workspace: DocumentsWorkspace }) {
  const ids = workspace.selection?.ids;
  if (!ids) return <p>Document selection unavailable.</p>;
  if (!ids.length) return <p>No PDFs selected.</p>;
  if (!workspace.effective.usable) return <p>The saved selection needs review.</p>;
  return <p>{ids.length} {ids.length === 1 ? 'PDF selected' : 'PDFs selected'} for this workspace.</p>;
}

export function DocumentRail({ workspace, documentLink }: {
  workspace: DocumentsWorkspace; documentLink?: string;
}) {
  return (
    <section className="dm-rail-docs" aria-labelledby="dm-rail-heading">
      <h2 id="dm-rail-heading">Session documents</h2>
      <ScopeSummary workspace={workspace} />
      {workspace.effective.usable && <ul className="dm-rail-selection">
        {workspace.effective.ids.map(id => {
          const row = workspace.rows.find(row => row.id === id);
          return <li key={id}><FileText aria-hidden="true" />{row?.filename}</li>;
        })}
      </ul>}
      {documentLink && <Link className="dm-button dm-quiet" to={documentLink}>Manage PDFs</Link>}
    </section>
  );
}

function rowStatus(row: DocumentView, workspace: DocumentsWorkspace) {
  if (workspace.job?.id === row.id) {
    if (workspace.job.checking) return 'Checking status';
    if (workspace.job.kind === 'index') return 'Indexing';
    if (workspace.job.kind === 'delete') return 'Withdrawing';
  }
  switch (row.status) {
    case 'ready': return 'Ready';
    case 'processing': return 'Awaiting indexing or retry';
    case 'uploading': return 'Upload unconfirmed';
    case 'error': return 'Processing failed';
    case 'deleting': return 'Withdrawn';
  }
}

export function DocumentsPanel({ workspace }: { workspace: DocumentsWorkspace }) {
  const { hash } = useLocation();
  const focused = useRef('');
  const fileInput = useRef<HTMLInputElement>(null);
  const confirm = useRef<HTMLDialogElement>(null);
  const [deleting, setDeleting] = useState<DocumentView>();
  const [dragging, setDragging] = useState(false);
  const busy = Boolean(workspace.job || workspace.refreshing);
  const usage = publishedUsage(workspace.rows);
  const ids = workspace.selection?.ids ?? [];
  const invalidScope = ids.length !== workspace.effective.ids.length;
  const transferComplete = workspace.progress?.total && workspace.progress.loaded === workspace.progress.total;
  const [scopeNotice, setScopeNotice] = useState(false);
  useEffect(() => {
    if (!hash) focused.current = '';
    if (!/^#doc_[a-f0-9]{32}$/.test(hash) || hash === focused.current) return;
    const target = document.getElementById(hash.slice(1));
    if (target) {
      focused.current = hash;
      target.focus();
    }
  }, [hash, workspace.rows]);

  function drop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    if (!busy && workspace.load === 'ready') {
      void workspace.upload(Array.from(event.dataTransfer.files));
    }
  }

  function toggle(id: string) {
    const removing = ids.includes(id);
    const next = removing ? ids.filter(item => item !== id) : [...ids, id];
    const eligible = eligibleScope(next, workspace.rows);
    setScopeNotice(!removing && !eligible.withinLimits);
    if (removing || eligible.withinLimits) workspace.saveSelection(next);
  }

  return (
    <section className="dm-pdfs" aria-labelledby="dm-pdf-library">
      <header className="dm-pdf-header">
        <h2 id="dm-pdf-library">PDF library</h2>
        <button className="dm-button dm-quiet" disabled={busy} onClick={() => void workspace.refresh()}>
          <RefreshCw aria-hidden="true" /> Refresh status
        </button>
      </header>
      {workspace.load === 'loading' && <p role="status">Loading your PDFs…</p>}
      {workspace.load === 'unavailable' && <p role="status">PDF management is unavailable on this deployment.</p>}
      {workspace.load === 'error' && <p role="alert">Could not verify your PDF library. Refresh status to try again.</p>}
      {workspace.load === 'ready' && (
        <>
          <div className={`dm-drop ${dragging ? 'dm-drop-active' : ''}`} onDrop={drop}
            onDragOver={event => { event.preventDefault(); if (!busy) setDragging(true); }}
            onDragLeave={event => {
              if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
            }}>
            <input ref={fileInput} type="file" accept=".pdf,application/pdf" multiple hidden onChange={event => {
              const files = Array.from(event.currentTarget.files ?? []);
              event.currentTarget.value = '';
              if (files.length) void workspace.upload(files);
            }} />
            <button className="dm-button dm-primary" disabled={busy} onClick={() => fileInput.current?.click()}>
              <Upload aria-hidden="true" /> Add PDFs
            </button>
            <p>Drop PDFs here or choose files. Default limits are {DEFAULT_FILES} PDFs, 50 MiB each and 100 MiB per session.</p>
          </div>
          <p className="dm-pdf-usage">
            Listed PDF payload {usage.files ? fileSize(usage.bytes) : '0 MiB'} across {usage.files} {usage.files === 1 ? 'PDF' : 'PDFs'}.
          </p>
          <details className="dm-pdf-limits">
            <summary>Processing limits</summary>
            <p>Defaults per PDF are 1,000 pages, 64,000 extracted characters per page, 4 million total characters and 4,096 chunks.
              A session defaults to 8 million extracted characters, 8,192 chunks and 8,192 indexed vectors.</p>
            <p>The server enforces configured limits. Payload shown here measures finalized PDF metadata. Pending charges and physical disk usage may differ.</p>
          </details>
          <div className="dm-pdf-scope">
            <h3>Selected document scope</h3>
            <ScopeSummary workspace={workspace} />
            {workspace.scopeIssue && <p className="dm-notice">{workspace.scopeIssue}</p>}
            {invalidScope && <button className="dm-button dm-quiet" disabled={busy}
              onClick={() => workspace.saveSelection(workspace.effective.ids)}>Remove unavailable PDFs from selection</button>}
            {ids.length > 0 && <button className="dm-button dm-quiet" disabled={busy}
              onClick={() => { setScopeNotice(false); workspace.saveSelection([]); }}>Clear selection</button>}
            {(!workspace.effective.withinLimits || scopeNotice) && <p className="dm-notice" role="alert">
              A scope can include up to 16 ready PDFs and 16,384 indexed chunks. Remove PDFs to reduce the scope.
            </p>}
          </div>
          {workspace.job && <div className="dm-pdf-job" aria-label="Document operation">
            <p role="status">{workspace.job.checking ? 'Checking document status' :
              workspace.job.kind === 'upload' ? (transferComplete ? 'Waiting for upload confirmation' : 'Uploading PDFs') :
              workspace.job.kind === 'index' ? 'Indexing PDF' :
              workspace.job.kind === 'delete' ? 'Checking deletion' : 'Saving selected scope'}</p>
            {workspace.progress && (
              <progress aria-label={`Upload transfer for batch ${workspace.progress.batch} of ${workspace.progress.batches}`}
                max={workspace.progress.total ?? undefined}
                value={workspace.progress.total ? workspace.progress.loaded : undefined} />
            )}
            {!workspace.job.checking && (workspace.job.kind === 'upload' || workspace.job.kind === 'index') &&
              <button className="dm-button dm-quiet" onClick={workspace.cancel}>Stop request</button>}
          </div>}
          {workspace.messages.length > 0 && <ul className="dm-pdf-messages" aria-live="polite">
            {workspace.messages.map((message, index) =>
              <li className={message.error ? 'dm-notice' : ''} key={index}>{message.text}</li>)}
          </ul>}
          {workspace.rows.length === 0 ? <p className="dm-pdf-empty">No PDFs yet. Add a PDF to prepare it for selection.</p> :
            <ul className="dm-pdf-rows" aria-label="Session PDFs">{workspace.rows.map(row => {
              const selectable = eligibleScope([row.id], [row]).usable;
              const content = row.status === 'processing' || row.status === 'ready';
              return (
                <li key={row.id} id={row.id} tabIndex={-1} className="dm-pdf-row">
                  <div className="dm-pdf-meta">
                    <label className="dm-pdf-name">
                      <input type="checkbox" checked={ids.includes(row.id)} disabled={
                        busy || !workspace.selection || !selectable || invalidScope
                      } aria-label={`Select ${row.filename}`} onChange={() => toggle(row.id)} />
                      <span>{row.filename}</span>
                    </label>
                    <div className="dm-pdf-details">
                      <span className={`dm-pdf-state dm-pdf-${row.status}`}>{rowStatus(row, workspace)}</span>
                      {row.file_size > 0 && <span>{fileSize(row.file_size)}</span>}
                      {row.status === 'ready' && <span>
                        {row.page_count} {row.page_count === 1 ? 'page' : 'pages'} · {row.chunk_count}{' '}
                        {row.chunk_count === 1 ? 'chunk' : 'chunks'}
                      </span>}
                    </div>
                  </div>
                  <div className="dm-pdf-actions">
                    {(row.status === 'processing' || (row.status === 'error' && row.file_size > 0)) &&
                      <button className="dm-button dm-quiet" disabled={busy} onClick={() => void workspace.index(row)}>
                        {row.status === 'error' ? 'Retry indexing' : 'Index PDF'}
                      </button>}
                    {content && <a className="dm-button dm-quiet" href={documentAttachment(row.id)} download
                      aria-label={`Download ${row.filename}`}><Download aria-hidden="true" /> PDF</a>}
                    <button className="dm-button dm-quiet dm-end" disabled={busy} aria-label={`Delete ${row.filename}`}
                      onClick={() => { setDeleting(row); confirm.current?.showModal(); }}>
                      {row.status === 'deleting' ? 'Check cleanup' : 'Delete'}
                    </button>
                  </div>
                </li>
              );
            })}</ul>}
        </>
      )}
      <dialog className="dm-dialog dm-confirm" ref={confirm} aria-labelledby="dm-delete-heading"
        onClose={() => setDeleting(undefined)}>
        <h2 id="dm-delete-heading">{deleting?.status === 'deleting' ? 'Verify PDF cleanup?' : 'Delete this PDF?'}</h2>
        <p>{deleting?.filename} will be unavailable for selection once withdrawn.</p>
        <div className="dm-dialog-actions">
          <button className="dm-button dm-quiet" autoFocus onClick={() => confirm.current?.close()}>Go back</button>
          <button className="dm-button dm-primary" onClick={() => {
            confirm.current?.close();
            if (deleting) void workspace.remove(deleting);
          }}>{deleting?.status === 'deleting' ? 'Check cleanup' : 'Delete PDF'}</button>
        </div>
      </dialog>
    </section>
  );
}
