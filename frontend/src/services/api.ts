import axios, { InternalAxiosRequestConfig } from 'axios';
import { AuthTokens, ChatMessage, LoginCredentials, RegisterCredentials, User } from '@/types';
import type { DocumentBatchResponse, DocumentMeta } from '@/types';

const API_BASE_URL = import.meta.env.VITE_API_URL || '/api/v1';
const SESSION_KEY = 'docmind.authSession';
const LEGACY_ACCESS_KEY = 'access_token';
const LEGACY_REFRESH_KEY = 'refresh_token';

export const SESSION_CHANGE_EVENT = 'auth:session-change';
const publicClient = axios.create({ baseURL: API_BASE_URL, timeout: 30000 });

type Session = AuthTokens & { id: string };
type SessionRequest = InternalAxiosRequestConfig & {
  sessionId?: string;
  accessToken?: string;
  authRetried?: boolean;
};

function readSession(): Session | null {
  const stored = localStorage.getItem(SESSION_KEY);
  if (stored !== null) {
    try {
      const { id, access_token, refresh_token } = JSON.parse(stored);
      if (typeof id === 'string' && id &&
          typeof access_token === 'string' && typeof refresh_token === 'string' &&
          (access_token || refresh_token)) {
        return { id, access_token, refresh_token, token_type: 'bearer' };
      }
    } catch {
      // Ignore invalid persisted session state.
    }
    return null;
  }

  const access = localStorage.getItem(LEGACY_ACCESS_KEY) || '';
  const refresh = localStorage.getItem(LEGACY_REFRESH_KEY) || '';
  return access || refresh
    ? { id: 'legacy', access_token: access, refresh_token: refresh, token_type: 'bearer' }
    : null;
}

class ApiClient {
  private client = axios.create({ baseURL: API_BASE_URL, timeout: 30000 });
  private session = readSession();
  private sessionController = new AbortController();
  private confirmedSessionId: string | null = null;
  private pendingRefresh?: { id: string; promise: Promise<Session> };

  constructor() {
    window.addEventListener('storage', (event) => {
      if (event.key === null || [SESSION_KEY, LEGACY_ACCESS_KEY, LEGACY_REFRESH_KEY].includes(event.key)) {
        this.syncSession();
      }
    });

    this.client.interceptors.request.use((config: SessionRequest) => {
      const session = this.requireSession(config.sessionId, config.url === '/auth/me');
      config.sessionId = session.id;
      config.accessToken = session.access_token;
      if (session.access_token) {
        config.headers.Authorization = 'Bearer ' + session.access_token;
      }
      config.signal = this.sessionController.signal;
      return config;
    }, (error) => { throw error; }, { synchronous: true });

    this.client.interceptors.response.use(
      (response) => {
        this.requireSession((response.config as SessionRequest).sessionId, true);
        return response;
      },
      async (error: unknown) => {
        if (!axios.isAxiosError(error) || error.response?.status !== 401) throw error;

        const config = error.config as SessionRequest | undefined;
        if (!config?.sessionId) throw error;
        this.requireSession(config.sessionId, true);
        if (config.authRetried) {
          this.expireSession(config.sessionId, config.accessToken);
          throw error;
        }

        config.authRetried = true;
        await this.refresh(config.sessionId, config.accessToken);
        return this.client(config);
      }
    );
  }

  private replaceSession(next: Session | null, notify: boolean) {
    const changed = this.session?.id !== next?.id ||
      (next?.id === 'legacy' && this.session?.refresh_token !== next.refresh_token);
    this.session = next;
    if (changed) {
      this.sessionController.abort();
      this.sessionController = new AbortController();
      this.confirmedSessionId = null;
      if (notify) window.dispatchEvent(new Event(SESSION_CHANGE_EVENT));
    }
  }

  private syncSession() {
    this.replaceSession(readSession(), true);
  }

  private requireSession(id?: string, allowUnconfirmed = false): Session {
    this.syncSession();
    if (!this.session || (id !== undefined && id !== this.session.id) ||
        (!allowUnconfirmed && this.confirmedSessionId !== this.session.id)) {
      throw new axios.CanceledError('Authentication session changed');
    }
    return this.session;
  }

  private saveSession(session: Session) {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    localStorage.removeItem(LEGACY_ACCESS_KEY);
    localStorage.removeItem(LEGACY_REFRESH_KEY);
    this.replaceSession(session, false);
  }

  private expireSession(id: string, failedAccess?: string) {
    const active = this.requireSession(id, true);
    if (active.access_token === failedAccess) {
      this.clearTokens(id, failedAccess);
      if (!this.session) window.dispatchEvent(new Event(SESSION_CHANGE_EVENT));
    }
  }

  private async refresh(id: string, failedAccess?: string): Promise<Session> {
    const active = this.requireSession(id, true);
    if (active.access_token !== failedAccess) return active;
    if (this.pendingRefresh?.id === id) return this.pendingRefresh.promise;

    const signal = this.sessionController.signal;
    const rotate = async () => {
      const current = this.requireSession(id, true);
      if (current.access_token !== failedAccess) return current;
      if (!current.refresh_token) {
        this.expireSession(id, failedAccess);
        throw new axios.CanceledError('Authentication session expired');
      }

      try {
        const { data } = await publicClient.post<AuthTokens>(
          '/auth/refresh', { refresh_token: current.refresh_token }, { signal }
        );
        this.requireSession(id, true);
        const replacement = { ...data, id };
        this.saveSession(replacement);
        return replacement;
      } catch (error) {
        const latest = this.requireSession(id, true);
        if (latest.refresh_token !== current.refresh_token) return latest;
        if (axios.isAxiosError(error) && error.response?.status === 401) {
          this.expireSession(id, failedAccess);
        }
        throw error;
      }
    };

    const promise = Promise.resolve(navigator.locks
      ? navigator.locks.request('docmind:refresh', { signal }, rotate)
      : rotate()
    ).finally(() => {
      if (this.pendingRefresh?.promise === promise) this.pendingRefresh = undefined;
    });
    this.pendingRefresh = { id, promise };
    return promise;
  }

  public setTokens(tokens: AuthTokens): string {
    const id = crypto.getRandomValues(new Uint32Array(4)).join('-');
    this.saveSession({ ...tokens, id });
    return id;
  }

  public clearTokens(expectedId?: string, expectedAccess?: string): string | undefined {
    this.syncSession();
    if ((expectedId !== undefined && this.session?.id !== expectedId) ||
        (expectedAccess !== undefined && this.session?.access_token !== expectedAccess)) {
      return undefined;
    }
    const refreshToken = this.session?.refresh_token;
    localStorage.removeItem(LEGACY_ACCESS_KEY);
    localStorage.removeItem(LEGACY_REFRESH_KEY);
    localStorage.removeItem(SESSION_KEY);
    this.replaceSession(null, false);
    return refreshToken;
  }

  public getSessionId(): string | null {
    return this.session?.id ?? null;
  }

  public confirmSession(id: string) {
    this.requireSession(id, true);
    this.confirmedSessionId = id;
  }

  public getClient() {
    return this.client;
  }

  public async fetchAuthenticated(path: string, init: RequestInit): Promise<Response> {
    const session = this.requireSession();
    const sessionSignal = this.sessionController.signal;
    const signal = init.signal ? AbortSignal.any([sessionSignal, init.signal]) : sessionSignal;
    const send = (current: Session) => {
      signal.throwIfAborted();
      const headers = new Headers(init.headers);
      if (current.access_token) headers.set('Authorization', 'Bearer ' + current.access_token);
      return fetch(API_BASE_URL + path, { ...init, headers, signal });
    };

    let response = await send(session);
    this.requireSession(session.id);
    // Retrying an HTTP 401 happens before a stream body is accepted or read.
    if (response.status === 401) {
      void response.body?.cancel().catch(() => undefined);
      signal.throwIfAborted();
      const current = await this.refresh(session.id, session.access_token);
      this.requireSession(session.id);
      response = await send(current);
      this.requireSession(session.id);
      if (response.status === 401) this.expireSession(session.id, current.access_token);
    }
    return response;
  }
}

export const apiClient = new ApiClient();

export function getAuthErrorMessage(error: unknown, fallback: string): string {
  if (!axios.isAxiosError(error)) return fallback;
  const detail: unknown = error.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail) && typeof detail[0]?.msg === 'string') return detail[0].msg;
  return fallback;
}

export const authService = {
  register: async (data: RegisterCredentials): Promise<AuthTokens> => {
    const response = await publicClient.post<AuthTokens>('/auth/register', data);
    return response.data;
  },

  login: async (credentials: LoginCredentials): Promise<AuthTokens> => {
    const response = await publicClient.post<AuthTokens>('/auth/login', credentials);
    return response.data;
  },

  logout: async (refreshToken: string) => {
    await publicClient.post('/auth/logout', { refresh_token: refreshToken });
  },

  getMe: async (): Promise<User> => {
    const response = await apiClient.getClient().get<User>('/auth/me');
    return response.data;
  },
};

// Chat Service
export const chatService = {
  listChats: async (params?: { page?: number; page_size?: number }) => {
    const response = await apiClient.getClient().get('/chats/', { params });
    return response.data;
  },

  createChat: async (data: { title: string; document_ids?: string[]; llm_provider?: string; system_prompt?: string }) => {
    const response = await apiClient.getClient().post('/chats/', data);
    return response.data;
  },

  getChat: async (chatId: string) => {
    const response = await apiClient.getClient().get(`/chats/${chatId}`);
    return response.data;
  },

  getChatWithMessages: async (chatId: string) => {
    const response = await apiClient.getClient().get<{ messages: ChatMessage[] }>(`/chats/${chatId}/messages`);
    return response.data;
  },

  updateChat: async (chatId: string, data: Partial<{ title: string; llm_provider: string; system_prompt: string | null }>) => {
    const response = await apiClient.getClient().patch(`/chats/${chatId}`, data);
    return response.data;
  },

  deleteChat: async (chatId: string) => {
    await apiClient.getClient().delete(`/chats/${chatId}`);
  },

  clearChat: async (chatId: string) => {
    await apiClient.getClient().post(`/chats/${chatId}/clear`);
  },

  sendMessage: async (chatId: string, message: string, options?: Partial<{ llm_provider: string; retrieval_k: number }>) => {
    const response = await apiClient.getClient().post('/query/', {
      question: message,
      chat_id: chatId,
      ...options,
    });
    return response.data;
  },

  streamMessage: async (chatId: string, message: string, requestId: string, signal: AbortSignal, llmProvider?: string) => {
    return apiClient.fetchAuthenticated('/query/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify({ question: message, chat_id: chatId, request_id: requestId, llm_provider: llmProvider }),
      signal,
    });
  },
};

// Document Service
export function documentError(error: unknown) {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail;
    if (typeof detail?.code === 'string' && typeof detail?.message === 'string') {
      return { code: detail.code, message: detail.message, documentId: detail.document_id as string | undefined };
    }
    if (error.response?.status === 413) {
      return { code: 'request_too_large', message: 'The upload request is too large. Try fewer or smaller PDFs.' };
    }
  }
  return { code: 'unconfirmed', message: 'The result could not be confirmed. Check the document list before trying again.' };
}

export const documentService = {
  uploadDocument: async (file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    const response = await apiClient.getClient().post<DocumentMeta>('/documents/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  },

  uploadDocuments: async (files: File[]) => {
    const formData = new FormData();
    files.forEach((file) => formData.append('files', file));
    const response = await apiClient.getClient().post<DocumentBatchResponse>('/documents/upload-multi', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  },

  listDocuments: async (params?: { page?: number; page_size?: number; status?: string }) => {
    const response = await apiClient.getClient().get<{ documents: DocumentMeta[] }>('/documents/', { params });
    return response.data;
  },

  getDocument: async (docId: string) => {
    const response = await apiClient.getClient().get(`/documents/${docId}`);
    return response.data;
  },

  deleteDocument: async (docId: string) => {
    await apiClient.getClient().delete(`/documents/${docId}`);
  },

  reprocessDocument: async (docId: string) => {
    const response = await apiClient.getClient().post<{ id: string; status: DocumentMeta['status']; message: string }>(`/documents/${docId}/reprocess`);
    return response.data;
  },
};

// Health Service
export const healthService = {
  check: async () => {
    const response = await publicClient.get('/health/');
    return response.data;
  },

  checkReadiness: async () => {
    const response = await publicClient.get('/health/ready');
    return response.data;
  },
};

export default apiClient;
