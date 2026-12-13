import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import AccountTransition from './pages/account-transition';
import './styles/globals.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AccountTransition />
  </StrictMode>
);
