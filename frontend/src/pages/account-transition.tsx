import { useEffect } from 'react';
import { BrowserRouter, Route, Routes } from 'react-router-dom';
import { clearStoredAccountCredentials } from '@/lib/account-storage';
import { NotFoundPage } from './not-found';

const accountPaths = ['/', '/login', '/register', '/chat', '/chat/:chatId', '/documents', '/settings'];

function TransitionNotice() {
  return (
    <main className="mx-auto flex min-h-screen max-w-2xl flex-col justify-center gap-4 px-6 py-16">
      <p className="font-semibold">DocMind</p>
      <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">
        Account access has ended
      </h1>
      <p className="text-base leading-relaxed">
        Sign-in, registration, and account workspaces have been retired.
        The anonymous workspace is still in development.
      </p>
    </main>
  );
}

export default function AccountTransition() {
  useEffect(clearStoredAccountCredentials, []);

  return (
    <BrowserRouter>
      <Routes>
        {accountPaths.map((path) => <Route key={path} path={path} element={<TransitionNotice />} />)}
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </BrowserRouter>
  );
}
