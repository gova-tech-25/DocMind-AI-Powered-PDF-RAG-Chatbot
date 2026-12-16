import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { clearStoredAccountCredentials } from '../../lib/account-storage';
import { SessionController } from './session-controller';

export function useSession() {
  const channel = useRef<BroadcastChannel>();
  const [controller] = useState(() => new SessionController(signal => channel.current?.postMessage(signal)));
  const state = useSyncExternalStore(controller.subscribe, controller.getSnapshot);

  useEffect(() => {
    clearStoredAccountCredentials();
    if (typeof BroadcastChannel === 'function') {
      channel.current = new BroadcastChannel('docmind-session-v1');
      channel.current.onmessage = ({ data }) => {
        if (data === 'changed' || data === 'continued') {
          void controller.restore(data === 'changed' ? 'changed' : 'passive');
        }
      };
    }
    const resume = () => {
      if (document.visibilityState === 'visible') void controller.restore();
    };
    void controller.restore();
    window.addEventListener('focus', resume);
    window.addEventListener('pageshow', resume);
    document.addEventListener('visibilitychange', resume);
    return () => {
      window.removeEventListener('focus', resume);
      window.removeEventListener('pageshow', resume);
      document.removeEventListener('visibilitychange', resume);
      channel.current?.close();
      channel.current = undefined;
    };
  }, [controller]);

  useEffect(() => {
    if (state.phase !== 'active' || state.expiresAt === undefined) return;
    const remaining = state.expiresAt - Date.now();
    // A skewed client clock should not cause a tight loop of passive requests.
    const delay = remaining > 0 ? Math.min(remaining, 3_600_000) : 30_000;
    const timer = window.setTimeout(() => {
      void controller.restore(Date.now() >= state.expiresAt! ? 'deadline' : 'passive');
    }, delay);
    return () => window.clearTimeout(timer);
  }, [controller, state.phase, state.expiresAt]);

  return { state, controller };
}
