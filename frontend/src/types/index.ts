// API Types
export interface User {
  id: string;
  email: string;
  full_name: string | null;
  is_active: boolean;
  is_superuser: boolean;
  created_at: string;
  updated_at: string;
  last_login: string | null;
  default_llm_provider: string;
  retrieval_k: number;
}

export interface AuthTokens {
  access_token: string;
  refresh_token: string;
  token_type: string;
}

export interface LoginCredentials {
  email: string;
  password: string;
  remember_me?: boolean;
}

export interface RegisterCredentials {
  email: string;
  password: string;
  full_name?: string;
}

export interface ChatSession {
  id: string;
  user_id: string;
  title: string;
  document_ids: string[];
  message_count: number;
  created_at: string;
  updated_at: string;
  llm_provider: string;
  system_prompt?: string | null;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
  sources?: Source[];
  tokens_used?: number;
  model_used?: string;
}

export interface Source {
  file: string;
  page: number;
  source_id?: string | null;
  document_id?: string | null;
  rank?: number | null;
  chunk_id?: string;
  score?: number;
  excerpt?: string;
}

export interface DocumentMeta {
  id: string;
  user_id: string;
  original_filename: string;
  file_size: number;
  page_count: number;
  chunk_count: number;
  mime_type: string;
  status: 'uploading' | 'processing' | 'ready' | 'error' | 'deleting';
  error_code?: string | null;
  error_message: string | null;
  created_at: string;
  processed_at: string | null;
}

export interface DocumentUploadOutcome {
  original_filename: string;
  document_id?: string | null;
  status: DocumentMeta['status'] | 'rejected';
  success: boolean;
  error_code?: string | null;
  error_message?: string | null;
}

export interface DocumentBatchResponse {
  outcomes: DocumentUploadOutcome[];
  succeeded: number;
  failed: number;
}

export interface QueryRequest {
  question: string;
  chat_id?: string;
  llm_provider?: string;
  retrieval_k?: number;
  stream?: boolean;
}

export interface QueryResponse {
  answer: string;
  sources: Source[];
  chat_id?: string;
  tokens_used?: number;
  model_used?: string;
  message_id?: string;
}

export type StreamEvent = { request_id: string } & (
  | { type: 'start'; mode: 'native' | 'buffered' | 'no_evidence' | 'replay' }
  | { type: 'delta' | 'error'; content: string }
  | { type: 'complete'; result: QueryResponse & { message_id: string } }
  | { type: 'cancelled' }
);

export interface HealthStatus {
  status: string;
  version: string;
  environment: string;
}

export interface ReadinessStatus {
  status: string;
  checks: Record<string, boolean>;
  details?: Record<string, string>;
}

export interface Pagination<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface LLMProvider {
  value: string;
  label: string;
  icon?: string;
}

export const LLM_PROVIDERS: LLMProvider[] = [
  { value: 'gemini', label: 'Google Gemini' },
  { value: 'groq', label: 'Groq' },
  { value: 'ollama', label: 'Ollama (Local)' },
  { value: 'huggingface', label: 'HuggingFace' },
];
