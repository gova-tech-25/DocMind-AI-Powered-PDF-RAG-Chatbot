import { useEffect, useMemo, useState } from 'react';
import { ArrowUp, BookOpen, Download, MessageSquare, Square } from 'lucide-react';
import { Link } from 'react-router-dom';
import { documentAttachment, type DocumentView } from '../documents/document-api';
import type { DocumentsWorkspace } from '../documents/use-documents';
import { MetricsCache } from '../query-metrics/metrics-cache';
import { createMetricsReader, metricsTarget } from '../query-metrics/query-metrics-api';
import { QueryMetricsPanel } from '../query-metrics/query-metrics-panel';
import type { SessionController } from '../session/session-controller';
import type { ChatMessage, Citation, ResponseMode } from './chat-protocol';
import { useChat } from './use-chat';
import './chat.css';

const labels = {
  answered: 'Validated answer', partial: 'Partial answer', conflicting: 'Conflicting evidence',
  ambiguous: 'Clarification needed', insufficient_evidence: 'Insufficient evidence',
};

function Sources({ citations, rows, documentLink }: {
  citations: Citation[]; rows: DocumentView[]; documentLink: string;
}) {
  if (!citations.length) return null;
  return (
    <ul className="dm-chat-sources" aria-label="Sources">
      {citations.map((source, index) => {
        const row = source.document_id && rows.find(item => item.id === source.document_id);
        const available = row && (row.status === 'ready' || row.status === 'processing') ? row : undefined;
        return (
          <li key={index}>
            <details>
              <summary><BookOpen aria-hidden="true" /><span>{source.file} · Page {source.page}</span></summary>
              {source.excerpt && <blockquote>{source.excerpt}</blockquote>}
              {available ? <div className="dm-source-actions">
                <Link className="dm-button dm-quiet" to={`${documentLink}#${available.id}`}>View document</Link>
                <a className="dm-button dm-quiet" href={documentAttachment(available.id)} download>
                  <Download aria-hidden="true" /> Download PDF
                </a>
              </div> : <p className="dm-source-unavailable">The original PDF is unavailable in this workspace.</p>}
            </details>
          </li>
        );
      })}
    </ul>
  );
}

function Message({ message, rows, documentLink, metrics }: {
  message: ChatMessage; rows: DocumentView[]; documentLink: string; metrics: MetricsCache;
}) {
  const title = message.role === 'user' ? 'You' : message.response_mode === 'retrieval'
    ? 'Retrieved evidence' : message.generation_status ? labels[message.generation_status] : 'Assistant response';
  return (
    <article className={`dm-chat-message dm-chat-${message.role}`} aria-label={title}>
      <h3>{title}</h3>
      <p className="dm-chat-copy">{message.content}</p>
      <Sources citations={message.citations} rows={rows} documentLink={documentLink} />
      {message.role === 'assistant' && <QueryMetricsPanel cache={metrics}
        target={metricsTarget(message.query_request_id, message.response_mode)} />}
    </article>
  );
}

export function ConversationEntry({ workspace, documentLink }: { workspace: DocumentsWorkspace; documentLink: string }) {
  return (
    <section className="dm-empty" aria-labelledby="dm-empty-title">
      <span className="dm-tile"><MessageSquare aria-hidden="true" /></span>
      <h2 id="dm-empty-title">Ask about your PDFs</h2>
      <p>{workspace.scopeIssue ?? (workspace.load === 'loading' ? 'Checking your document workspace…' :
        workspace.load === 'unavailable' ? 'Document conversation is unavailable on this deployment.' :
          'Index a PDF and select it in Documents to begin.')}</p>
      <Link className="dm-button dm-quiet" to={documentLink}>View documents</Link>
    </section>
  );
}

export function ChatPanel({ workspace, generation, conversation, controller, documentLink }: {
  workspace: DocumentsWorkspace; generation: number; conversation: string;
  controller: SessionController; documentLink: string;
}) {
  const selected = workspace.selection?.ids ?? [];
  const metrics = useMemo(() => {
    const scope = controller.resourceScope(generation);
    return new MetricsCache(createMetricsReader(conversation, scope), scope.current);
  }, [controller, conversation, generation]);
  useEffect(() => metrics.connect(), [metrics]);
  const chat = useChat(controller, generation, conversation, selected, workspace.effective.usable, metrics.invalidate);
  const [question, setQuestion] = useState('');
  const [mode, setMode] = useState<ResponseMode>('retrieval');
  const count = [...question].length;
  const normalized = question.trim();
  const unavailable = !workspace.effective.usable;
  const blocked = !chat.scopeReady || mode === 'generation' && !chat.allowGeneration || chat.historyState !== 'ready';
  const canSend = !blocked && !chat.pending && !chat.reviewing && normalized.length > 0 && count <= 2000;

  return (
    <section className="dm-chat" aria-label="Document conversation">
      <div className="dm-chat-scope">
        <div>
          <h2>Selected documents</h2>
          {selected.length ? <ul aria-label="Current document scope">
            {selected.map(id => <li key={id}>{workspace.rows.find(row => row.id === id)?.filename ?? 'Unavailable PDF'}</li>)}
          </ul> : <p>No PDFs selected.</p>}
          {chat.scopeNotice && <p className="dm-notice" role="status">{chat.scopeNotice}</p>}
        </div>
        <div className="dm-source-actions">
          <Link to={documentLink} className="dm-button dm-quiet">Review documents</Link>
          {!unavailable && !chat.scopeReady && <button className="dm-button dm-quiet" type="button"
            disabled={chat.reviewing || Boolean(chat.pending)} onClick={() => void chat.reviewScope()}>
            {chat.reviewing ? 'Checking…' : 'Confirm query scope'}
          </button>}
        </div>
      </div>
      <div className="dm-chat-log" aria-label="Conversation history">
        <div className="dm-chat-history-actions">
          {chat.hasEarlier && <button className="dm-button dm-quiet" disabled={!!chat.pending}
            onClick={() => void chat.loadEarlier()}>Load earlier messages</button>}
          {chat.historyState !== 'loading' && <button className="dm-button dm-quiet" disabled={!!chat.pending}
            onClick={() => void chat.checkHistory()}>Check conversation</button>}
        </div>
        {chat.historyLimit && <p>The 200 most recently loaded messages are shown.</p>}
        {chat.historyState === 'loading' && <p role="status">Loading your conversation…</p>}
        {chat.historyState === 'error' && <p className="dm-notice" role="alert">Conversation history could not be verified. Check the conversation to retry.</p>}
        {chat.historyState === 'ready' && !chat.history.length && !chat.pending &&
          <p className="dm-chat-empty">Ask your first question about the selected PDFs.</p>}
        {chat.history.map(message => <Message key={message.id} message={message}
          rows={workspace.rows} documentLink={documentLink} metrics={metrics} />)}
        {chat.pending?.question && <article className="dm-chat-message dm-chat-user" aria-label="Pending question">
          <h3>Pending question</h3><p className="dm-chat-copy">{chat.pending.question}</p>
        </article>}
        {chat.pending && <p role="status">{chat.pending.stage}…</p>}
        {chat.notice && <p role="status">{chat.notice}</p>}
        {chat.metricsAttempt && <div aria-label="Most recent interrupted or failed request">
          <QueryMetricsPanel cache={metrics}
            target={metricsTarget(chat.metricsAttempt.id, chat.metricsAttempt.mode)} />
        </div>}
      </div>
      {chat.retry && <div className="dm-chat-retry">
        <p>{chat.canRetry ? 'Retry uses the same question, response mode, document scope and request ID.' :
          'The earlier request can only be retried with its original document scope.'}</p>
        <button className="dm-button dm-quiet" disabled={!chat.canRetry || !!chat.pending} onClick={() => {
          const attempt = chat.retry;
          if (attempt) void chat.submit(attempt.question, attempt.mode, attempt).then(ok => {
            if (ok) setQuestion(value => value.trim() === attempt.question ? '' : value);
          });
        }}>Retry same request</button>
      </div>}
      <form className="dm-chat-form" onSubmit={event => {
        event.preventDefault();
        if (canSend) void chat.submit(question, mode).then(ok => {
          if (ok) setQuestion(value => value.trim() === normalized ? '' : value);
        });
      }}>
        <label htmlFor="dm-question">Question</label>
        <textarea id="dm-question" value={question} rows={3} maxLength={4000} aria-describedby="dm-question-help"
          onChange={event => setQuestion(event.target.value)} placeholder="Ask about the selected PDFs"
          onKeyDown={event => {
            if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }
          }} />
        <p id="dm-question-help" className="dm-chat-hint">Ctrl or ⌘ + Enter to send · {count}/2,000 characters</p>
        <div className="dm-chat-form-actions">
          {chat.allowGeneration || mode === 'generation' ? <label className="dm-chat-mode">
            Response mode
            <select value={mode} onChange={event => setMode(event.target.value === 'generation' ? 'generation' : 'retrieval')}
              disabled={!!chat.pending}>
              <option value="retrieval">Retrieval only</option>
              <option value="generation" disabled={!chat.allowGeneration}>Validated generation</option>
            </select>
          </label> : <span className="dm-chat-hint">Retrieval only</span>}
          {chat.pending?.question ? <button type="button" className="dm-button dm-quiet" onClick={chat.stop}>
            <Square aria-hidden="true" /> Stop request
          </button> : <button type="submit" className="dm-button dm-primary" disabled={!canSend}>
            <ArrowUp aria-hidden="true" /> {chat.retry ? 'Send as new question' : 'Send question'}
          </button>}
        </div>
      </form>
    </section>
  );
}
