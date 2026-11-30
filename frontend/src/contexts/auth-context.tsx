import { createContext, useContext, useState, useEffect, useCallback, useRef, ReactNode } from 'react';
import toast from 'react-hot-toast';
import { User, AuthTokens, LoginCredentials, RegisterCredentials } from '@/types';
import { apiClient, authService, SESSION_CHANGE_EVENT } from '@/services/api';
import { clearAccountCache } from '@/lib/query-client';

interface AuthContextType {
  user: User | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  login: (credentials: LoginCredentials) => Promise<void>;
  registerAccount: (credentials: RegisterCredentials) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  const transition = useRef(0);

  const loadProfile = useCallback(async (sessionId: string | null) => {
    const attempt = ++transition.current;
    setUser(null);
    setIsLoading(sessionId !== null);
    clearAccountCache();
    toast.remove();
    if (!sessionId) return;

    try {
      const profile = await authService.getMe();
      if (transition.current !== attempt) {
        throw new Error('Authentication session changed');
      }
      apiClient.confirmSession(sessionId);
      setUser(profile);
    } finally {
      if (transition.current === attempt) setIsLoading(false);
    }
  }, []);

  const authenticate = useCallback(async (request: () => Promise<AuthTokens>) => {
    const attempt = transition.current;
    const tokens = await request();
    if (transition.current !== attempt) {
      void authService.logout(tokens.refresh_token).catch(() => undefined);
      throw new Error('Authentication session changed');
    }

    const sessionId = apiClient.setTokens(tokens);
    try {
      await loadProfile(sessionId);
    } catch (error) {
      if (apiClient.getSessionId() === sessionId) {
        const refreshToken = apiClient.clearTokens(sessionId);
        if (!apiClient.getSessionId()) await loadProfile(null);
        if (refreshToken) void authService.logout(refreshToken).catch(() => undefined);
      }
      throw error;
    }
  }, [loadProfile]);

  const login = useCallback(
    (credentials: LoginCredentials) => authenticate(() => authService.login(credentials)),
    [authenticate]
  );
  const registerAccount = useCallback(
    (credentials: RegisterCredentials) => authenticate(() => authService.register(credentials)),
    [authenticate]
  );

  const logout = useCallback(async () => {
    const sessionId = apiClient.getSessionId();
    if (!sessionId) return;
    const refreshToken = apiClient.clearTokens(sessionId);
    if (apiClient.getSessionId()) return;
    await loadProfile(null);
    if (refreshToken) {
      try {
        await authService.logout(refreshToken);
      } catch {
        if (!apiClient.getSessionId()) {
          toast.error('Signed out on this browser. The server could not confirm logout.');
        }
      }
    }
  }, [loadProfile]);

  useEffect(() => {
    const restore = () => {
      void loadProfile(apiClient.getSessionId()).catch(() => undefined);
    };
    window.addEventListener(SESSION_CHANGE_EVENT, restore);
    restore();
    return () => {
      transition.current += 1;
      window.removeEventListener(SESSION_CHANGE_EVENT, restore);
    };
  }, [loadProfile]);

  return (
    <AuthContext.Provider value={{ user, isAuthenticated: !!user, isLoading, login, registerAccount, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}
