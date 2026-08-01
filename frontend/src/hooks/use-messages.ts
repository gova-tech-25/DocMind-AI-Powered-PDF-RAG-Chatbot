import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { chatService } from '@/services/api';
import { StreamEvent } from '@/types';
import { useState, useCallback, useRef } from 'react';

export function useMessages(chatId: string | null) {
  const queryClient = useQueryClient();
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamedContent, setStreamedContent] = useState('');
  const abortControllerRef = useRef<AbortController | null>(null);

  const messages = useQuery({
    queryKey: ['messages', chatId],
    queryFn: () => chatService.getChatWithMessages(chatId!),
    enabled: !!chatId,
  });

  const sendMessage = useMutation({
    mutationFn: async ({ message, llmProvider }: { message: string; llmProvider?: string }) => {
      if (!chatId) throw new Error('No chat ID');

      setIsStreaming(true);
      setStreamedContent('');

      try {
        const token = localStorage.getItem('access_token');
        const response = await fetch(`${import.meta.env.VITE_API_URL || 'http://localhost:8000/api/v1'}/query/stream`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({
            question: message,
            chat_id: chatId,
            llm_provider: llmProvider,
          }),
        });

        if (!response.ok) throw new Error('Stream failed');

        const reader = response.body?.getReader();
        const decoder = new TextDecoder();
        let fullContent = '';
        let sources: StreamEvent['sources'] = [];

        if (reader) {
          while (true) {
            const { done, value } = await reader.read();
            if (done) break;

            const chunk = decoder.decode(value);
            const lines = chunk.split('\n');

            for (const line of lines) {
              if (line.startsWith('data: ')) {
                try {
                  const event: StreamEvent = JSON.parse(line.slice(6));
                  if (event.type === 'token' && event.content) {
                    fullContent += event.content;
                    setStreamedContent(fullContent);
                  }
                  if (event.type === 'sources' && event.sources) {
                    sources = event.sources;
                  }
                  if (event.done) break;
                } catch {
                  // Skip malformed JSON
                }
              }
            }
          }
        }

        return {
          answer: fullContent,
          sources,
          chat_id: chatId,
        };
      } finally {
        setIsStreaming(false);
      }
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['messages', chatId] });
      queryClient.invalidateQueries({ queryKey: ['chats'] });
    },
  });

  const stopStreaming = useCallback(() => {
    abortControllerRef.current?.abort();
    setIsStreaming(false);
  }, []);

  return {
    messages: messages.data?.messages ?? [],
    isLoading: messages.isLoading,
    error: messages.error,
    sendMessage,
    isStreaming,
    streamedContent,
    stopStreaming,
  };
}
