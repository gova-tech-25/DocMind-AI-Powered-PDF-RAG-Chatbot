import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { useAuth } from '@/contexts/auth-context';
import { consumeQueryStream } from '@/lib/query-stream';
import { apiClient, chatService } from '@/services/api';
import type { QueryResponse } from '@/types';

type Attempt = { requestId: string; question: string; chatId: string; sessionId: string };
type StreamState = Attempt & (
  | { status: 'streaming'; text: string }
  | { status: 'complete'; result: QueryResponse }
  | { status: 'cancelled' }
  | { status: 'failed'; error: string }
);

export function useMessages(chatId: string | null) {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const sessionId = user ? apiClient.getSessionId() : null;
  const [state, setState] = useState<StreamState | null>(null);
  const active = useRef<{ attempt: Attempt; controller: AbortController } | null>(null);

  useEffect(() => () => {
    const pending = active.current;
    if (pending?.attempt.chatId === chatId && pending.attempt.sessionId === sessionId) {
      active.current = null;
      pending.controller.abort();
    }
  }, [chatId, sessionId]);

  const messages = useQuery({
    queryKey: ['messages', chatId],
    queryFn: () => chatService.getChatWithMessages(chatId!),
    enabled: !!chatId && !!sessionId,
  });

  async function run(attempt: Attempt) {
    if (active.current || apiClient.getSessionId() !== attempt.sessionId) return;
    const controller = new AbortController();
    const pending = { attempt, controller };
    active.current = pending;
    setState({ ...attempt, status: 'streaming', text: '' });
    let provisional = '';
    let paint: number | undefined;

    const isCurrent = () => active.current === pending &&
      apiClient.getSessionId() === attempt.sessionId && !controller.signal.aborted;
    const clearPaint = () => window.clearTimeout(paint);
    try {
      const response = await chatService.streamMessage(attempt.chatId, attempt.question, attempt.requestId, controller.signal);
      if (!response.ok || !response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
        void response.body?.cancel().catch(() => undefined);
        throw new Error('The server could not start a response.');
      }

      await consumeQueryStream(response.body, attempt.requestId, controller.signal, (event) => {
        if (!isCurrent()) return;
        if (event.type === 'delta') {
          provisional += event.content;
          paint ??= window.setTimeout(() => {
            paint = undefined;
            if (isCurrent()) setState({ ...attempt, status: 'streaming', text: provisional });
          }, 40);
        } else if (event.type === 'complete') {
          clearPaint();
          setState({ ...attempt, status: 'complete', result: event.result });
          void queryClient.invalidateQueries({ queryKey: ['messages', attempt.chatId] });
          void queryClient.invalidateQueries({ queryKey: ['chats'] });
        } else if (event.type === 'error') {
          clearPaint();
          setState({ ...attempt, status: 'failed', error: event.content });
        } else if (event.type === 'cancelled') {
          clearPaint();
          setState({ ...attempt, status: 'cancelled' });
        }
      });
    } catch (error) {
      if (isCurrent()) {
        setState({ ...attempt, status: 'failed', error: error instanceof Error ? error.message : 'The response failed.' });
      }
    } finally {
      clearPaint();
      if (active.current === pending) active.current = null;
    }
  }

  const stream = state?.chatId === chatId && state?.sessionId === sessionId ? state : null;

  return {
    messages: messages.data?.messages ?? [],
    error: messages.error,
    refetch: messages.refetch,
    stream,
    sendMessage(question: string) {
      if (chatId && sessionId) {
        void run({ chatId, sessionId, question, requestId: crypto.randomUUID() });
      }
    },
    retryStream() {
      if (stream?.status === 'failed') void run(stream);
    },
    stopStreaming() {
      const pending = active.current;
      if (!pending || pending.attempt.chatId !== chatId || pending.attempt.sessionId !== sessionId) return;
      active.current = null;
      pending.controller.abort();
      setState({ ...pending.attempt, status: 'cancelled' });
    },
  };
}
