import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import AnonymousApp from './features/workspace/anonymous-app';
import './styles/globals.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AnonymousApp />
  </StrictMode>
);
