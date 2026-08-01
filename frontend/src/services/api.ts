import axios, { AxiosError, AxiosInstance, InternalAxiosRequestConfig } from 'axios';
import { AuthTokens, LoginCredentials, RegisterCredentials } from '@/types';

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000/api/v1';
const ACCESS_TOKEN_KEY = 'access_token';
const REFRESH_TOKEN_KEY = 'refresh_token';

class ApiClient {
  private client: AxiosInstance;
  private isRefreshing = false;
  private failedQueue: Array<{
    resolve: (value: string) => void;
    reject: (error: unknown) => void;
  }> = [];

  constructor() {
    this.client = axios.create({
      baseURL: API_BASE_URL,
      timeout: 30000,
    });

    this.setupInterceptors();
  }

  private setupInterceptors() {
    this.client.interceptors.request.use(
      (config: InternalAxiosRequestConfig) => {
        const token = localStorage.getItem(ACCESS_TOKEN_KEY);
        if (token) {
          config.headers.Authorization = `Bearer ${token}`;
        }
        return config;
      },
      (error: AxiosError) => {
        return Promise.reject(error);
      }
    );

    this.client.interceptors.response.use(
      (response) => response,
      async (error: AxiosError) => {
        const config = error.config as InternalAxiosRequestConfig & { _retry?: boolean };

        if (!config) {
          return Promise.reject(error);
        }

        if (error.response?.status === 401 && !config._retry) {
          if (this.isRefreshing) {
            try {
              const newToken = await new Promise<string>((resolve, reject) => {
                this.failedQueue.push({ resolve, reject });
              });
              config.headers.Authorization = `Bearer ${newToken}`;
              return this.client(config);
            } catch (err) {
              return Promise.reject(err);
            }
          }

          config._retry = true;
          return this.handleTokenRefresh(config, error);
        }

        return Promise.reject(error);
      }
    );
  }

  private async handleTokenRefresh(
    config: InternalAxiosRequestConfig,
    _error: AxiosError
  ) {
    this.isRefreshing = true;
    const refreshToken = localStorage.getItem(REFRESH_TOKEN_KEY);

    try {
      const response = await this.client.post('/auth/refresh', {
        refresh_token: refreshToken,
      });

      const { access_token, refresh_token } = response.data;
      localStorage.setItem(ACCESS_TOKEN_KEY, access_token);
      localStorage.setItem(REFRESH_TOKEN_KEY, refresh_token);

      this.failedQueue.forEach((promises) => {
        promises.resolve(access_token);
      });

      config.headers.Authorization = `Bearer ${access_token}`;
      return this.client(config);
    } catch (err) {
      localStorage.removeItem(ACCESS_TOKEN_KEY);
      localStorage.removeItem(REFRESH_TOKEN_KEY);
      this.failedQueue.forEach((promises) => {
        promises.reject(err);
      });
      this.failedQueue = [];

      window.dispatchEvent(new Event('auth:logout'));
      return Promise.reject(err);
    } finally {
      this.isRefreshing = false;
    }
  }

  public setTokens(tokens: AuthTokens) {
    localStorage.setItem(ACCESS_TOKEN_KEY, tokens.access_token);
    localStorage.setItem(REFRESH_TOKEN_KEY, tokens.refresh_token);
  }

  public clearTokens() {
    localStorage.removeItem(ACCESS_TOKEN_KEY);
    localStorage.removeItem(REFRESH_TOKEN_KEY);
  }

  public getClient(): AxiosInstance {
    return this.client;
  }
}

export const apiClient = new ApiClient();

// Auth Service
export const authService = {
  register: async (data: RegisterCredentials): Promise<AuthTokens> => {
    const response = await apiClient.getClient().post('/auth/register', data);
    return response.data;
  },

  login: async (credentials: LoginCredentials): Promise<AuthTokens> => {
    const response = await apiClient.getClient().post('/auth/login', credentials);
    return response.data;
  },

  logout: async (refreshToken: string): Promise<{ message: string }> => {
    const response = await apiClient.getClient().post('/auth/logout', {
      refresh_token: refreshToken,
    });
    return response.data;
  },

  getMe: async (): Promise<any> => {
    const response = await apiClient.getClient().get('/auth/me');
    return response.data;
  },

  refresh: async (refreshToken: string): Promise<AuthTokens> => {
    const response = await apiClient.getClient().post('/auth/refresh', {
      refresh_token: refreshToken,
    });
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
    const response = await apiClient.getClient().get(`/chats/${chatId}/messages`);
    return response.data;
  },

  updateChat: async (chatId: string, data: Partial<{ title: string; llm_provider: string; system_prompt: string }>) => {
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

  streamMessage: async (chatId: string, message: string, options?: Partial<{ llm_provider: string; retrieval_k: number }>) => {
    const response = await apiClient.getClient().post(
      '/query/stream',
      { question: message, chat_id: chatId, ...options },
      {
        responseType: 'text' as any,
        headers: { Accept: 'text/event-stream' },
      }
    );
    return response.data;
  },
};

// Document Service
export const documentService = {
  uploadDocument: async (file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    const response = await apiClient.getClient().post('/documents/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  },

  uploadDocuments: async (files: File[]) => {
    const formData = new FormData();
    files.forEach((file) => formData.append('files', file));
    const response = await apiClient.getClient().post('/documents/uploads', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  },

  listDocuments: async (params?: { page?: number; page_size?: number; status?: string }) => {
    const response = await apiClient.getClient().get('/documents/', { params });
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
    const response = await apiClient.getClient().post(`/documents/${docId}/reprocess`);
    return response.data;
  },
};

// Health Service
export const healthService = {
  check: async () => {
    const response = await apiClient.getClient().get('/health/');
    return response.data;
  },

  checkReadiness: async () => {
    const response = await apiClient.getClient().get('/health/ready');
    return response.data;
  },
};

export default apiClient;