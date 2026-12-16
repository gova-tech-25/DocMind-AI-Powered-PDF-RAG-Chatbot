import { Component, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import {
  ArrowRight, BookOpen, FileText, Layers, Menu, MessageSquare, ShieldCheck, X,
} from 'lucide-react';
import { BrowserRouter, Link, Navigate, NavLink, useLocation } from 'react-router-dom';
import AnalyticsPage from '../analytics/analytics-page';
import { ChatPanel, ConversationEntry } from '../chat/chat-panel';
import { chatId } from '../documents/document-api';
import { DocumentRail, DocumentsPanel } from '../documents/documents-panel';
import { useDocuments, type DocumentsWorkspace } from '../documents/use-documents';
import { useSession } from '../session/use-session';
import './workspace.css';

type Session = ReturnType<typeof useSession>;

class ShellBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <main className="dm-entry">
        <section className="dm-entry-card" aria-labelledby="dm-shell-error">
          <h1 id="dm-shell-error">The workspace could not open</h1>
          <p>Reload the page to check your session and try again.</p>
          <button className="dm-button dm-primary" onClick={() => window.location.reload()}>
            Reload page
          </button>
        </section>
      </main>
    );
  }
}

function Navigation({ onSelect, conversationId }: { onSelect?: () => void; conversationId?: string }) {
  const conversation = conversationId ? `/chat/${conversationId}` : '/chat';
  const documents = conversationId ? `/documents?conversation=${conversationId}` : '/documents';
  return (
    <nav className="dm-nav" aria-label="Workspace">
      <NavLink to={conversation} onClick={onSelect}><MessageSquare /> Conversation</NavLink>
      <NavLink to={documents} onClick={onSelect}><FileText /> Documents</NavLink>
    </nav>
  );
}

function SessionControls({ session }: { session: Session }) {
  const [confirm, setConfirm] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const { state, controller } = session;
  const expiry = state.expiresAt === undefined ? null : new Date(state.expiresAt);
  useEffect(() => {
    if (confirm) dialog.current?.showModal();
    else dialog.current?.close();
  }, [confirm]);

  return (
    <>
      {expiry && <p className="dm-expiry" role="status">Expires at <time dateTime={expiry.toISOString()}>
        {expiry.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', timeZoneName: 'short' })}
      </time></p>}
      {state.notice && <p className="dm-notice" role="alert">
        {state.notice === 'end' ? 'Could not confirm that the session ended.' : 'Could not confirm a renewal.'}
      </p>}
      <div className="dm-session-actions">
        <button className="dm-button dm-quiet" disabled={!!state.pending}
          onClick={() => void controller.continueSession()}>Continue session</button>
        <button className="dm-button dm-quiet dm-end" disabled={!!state.pending} onClick={() => setConfirm(true)}>
          End session
        </button>
      </div>
      <dialog className="dm-dialog dm-confirm" ref={dialog} aria-labelledby="dm-end-heading"
        onClose={() => setConfirm(false)}>
        <h2 id="dm-end-heading">End this session?</h2>
        <p>The workspace will close in every tab using this browser session.</p>
        <div className="dm-dialog-actions">
          <button className="dm-button dm-quiet" autoFocus onClick={() => setConfirm(false)}>Go back</button>
          <button className="dm-button dm-primary" onClick={() => {
            setConfirm(false);
            void controller.end();
          }}>End session</button>
        </div>
      </dialog>
    </>
  );
}

function WorkspaceRail({ workspace, documentLink, conversationId }: {
  workspace: DocumentsWorkspace; documentLink?: string; conversationId?: string;
}) {
  return (
    <aside className="dm-rail" aria-label="Document sidebar">
      <Navigation conversationId={conversationId} />
      <DocumentRail workspace={workspace} documentLink={documentLink} />
    </aside>
  );
}

function ActiveWorkspace({ session, documents, selectionTarget }: {
  session: Session; documents: boolean; selectionTarget?: string;
}) {
  const menu = useRef<HTMLDialogElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const workspace = useDocuments(session.controller, session.state.workspace, selectionTarget);
  const conversationId = chatId.safeParse(selectionTarget).data ?? workspace.selection?.id ?? undefined;
  const documentLink = conversationId ? `/documents?conversation=${conversationId}` : '/documents';
  useLayoutEffect(() => heading.current?.focus(), [documents]);

  return (
    <div className="dm-workspace">
      <WorkspaceRail workspace={workspace} documentLink={documents ? undefined : documentLink} conversationId={conversationId} />
      <main id="workspace-main" tabIndex={-1} className="dm-main">
        <header className="dm-workspace-heading">
          <button ref={menuButton} className="dm-button dm-quiet dm-menu"
            aria-haspopup="dialog" onClick={() => menu.current?.showModal()}><Menu /> Workspace menu</button>
          <h1 ref={heading} tabIndex={-1}>{documents ? 'Documents' : 'Conversation'}</h1>
        </header>
        {documents ? <DocumentsPanel workspace={workspace} /> : conversationId ? (
          <ChatPanel key={conversationId} workspace={workspace} generation={session.state.workspace}
            controller={session.controller} conversation={conversationId} documentLink={documentLink} />
        ) : <ConversationEntry workspace={workspace} documentLink={documentLink} />}
        <section className="dm-controls" aria-labelledby="dm-session-heading">
          <h2 id="dm-session-heading">Session</h2>
          <SessionControls session={session} />
        </section>
      </main>
      <dialog ref={menu} className="dm-dialog dm-drawer" aria-labelledby="dm-menu-heading"
        onClose={() => menuButton.current?.focus()}>
        <header>
          <h2 id="dm-menu-heading">Workspace menu</h2>
          <button className="dm-button dm-quiet dm-icon" aria-label="Close workspace menu"
            autoFocus onClick={() => menu.current?.close()}><X /></button>
        </header>
        <Navigation conversationId={conversationId} onSelect={() => {
          menu.current?.close();
          requestAnimationFrame(() => heading.current?.focus());
        }} />
      </dialog>
    </div>
  );
}

const ENTRY = {
  loading: ['Checking your session', 'DocMind is looking for an existing browser session.'],
  ready: ['A workspace for reading PDFs', 'Start a temporary workspace in this browser to use DocMind without an account.'],
  expired: ['Session expired', 'The previous workspace has closed. You can start a new anonymous session.'],
  ended: ['Session ended', 'The workspace has closed. You can start a new anonymous session.'],
  unavailable: ['Session temporarily unavailable', 'DocMind could not check your session. Retry when the connection or service is available.'],
  error: ['The session request could not be verified', 'Retry to check the current session with DocMind.'],
};

function Entry({ session }: { session: Session }) {
  const { state, controller } = session;
  const heading = useRef<HTMLHeadingElement>(null);
  const phase = state.phase === 'active' ? 'loading' : state.phase;
  const [title, description] = ENTRY[phase];
  const unavailable = phase === 'unavailable' || phase === 'error';
  useEffect(() => {
    if (phase !== 'loading') heading.current?.focus();
  }, [phase]);
  return (
    <main id="workspace-main" tabIndex={-1} className="dm-entry">
      <section className="dm-entry-card" aria-labelledby="dm-entry-heading" aria-busy={phase === 'loading' || state.pending === 'start'}>
        <span className="dm-tile"><BookOpen aria-hidden="true" /></span>
        <h1 id="dm-entry-heading" ref={heading} tabIndex={-1}>{title}</h1>
        <p>{description}</p>
        {phase === 'loading' ? <span className="dm-progress" role="status">Checking…</span> : (
          <button className="dm-button dm-primary" disabled={!!state.pending}
            onClick={() => void (unavailable ? controller.restore() : controller.start())}>
            {unavailable ? 'Retry session check' : state.pending === 'start' ? 'Starting…' : 'Start anonymous session'}
            <ArrowRight aria-hidden="true" />
          </button>
        )}
        {phase === 'ready' && <p className="dm-privacy"><ShieldCheck aria-hidden="true" /> Sessions expire after one hour of inactivity.</p>}
      </section>
    </main>
  );
}

function Shell() {
  const session = useSession();
  const { pathname, search } = useLocation();
  const { phase, workspace } = session.state;
  const chat = /^\/chat(?:\/[^/]+)?\/?$/.test(pathname);
  const documents = pathname === '/documents' || pathname === '/documents/';
  const selectionTarget = documents ? new URLSearchParams(search).get('conversation') ?? undefined :
    chat ? pathname.split('/')[2] || undefined : undefined;
  const terminal = phase === 'expired' || phase === 'ended' || phase === 'ready';

  if (['/login', '/register', '/settings'].includes(pathname) ||
      (terminal && ((chat && pathname !== '/chat') || (documents && search)))) {
    return <Navigate to="/" replace />;
  }
  if (phase === 'active' && pathname === '/') return <Navigate to="/chat" replace />;

  return (
    <div className="dm-app">
      <a href="#workspace-main" className="dm-skip">Skip to workspace</a>
      <header className="dm-header">
        <Link className="dm-brand" to={phase === 'active' ? '/chat' : '/'}>
          <span><Layers aria-hidden="true" /></span>DocMind
        </Link>
        <span className={`dm-status ${phase === 'active' ? 'dm-status-active' : ''}`} role="status">
          {phase === 'active' ? 'Anonymous session active' : phase === 'loading' ? 'Checking session' : 'Anonymous access'}
        </span>
        <Link className="dm-button dm-quiet" to="/analytics">Research analytics</Link>
      </header>
      {pathname !== '/' && !chat && !documents ? (
        <main id="workspace-main" tabIndex={-1} className="dm-entry">
          <section className="dm-entry-card">
            <h1>Page not found</h1>
            <Link className="dm-button dm-primary" to="/">Go to workspace <ArrowRight /></Link>
          </section>
        </main>
      ) : phase === 'active' ? (
        <ActiveWorkspace key={`${workspace}:${selectionTarget ?? 'default'}`} session={session} documents={documents}
          selectionTarget={selectionTarget} />
      ) : <Entry session={session} />}
    </div>
  );
}

function AppRoutes() {
  const { pathname } = useLocation();
  return pathname === '/analytics' || pathname === '/analytics/' ? <AnalyticsPage /> : <Shell />;
}

export default function AnonymousApp() {
  return <BrowserRouter><AppRoutesBoundary /></BrowserRouter>;
}

function AppRoutesBoundary() {
  const { pathname } = useLocation();
  return <ShellBoundary key={pathname.startsWith('/analytics') ? 'analytics' : 'workspace'}><AppRoutes /></ShellBoundary>;
}
