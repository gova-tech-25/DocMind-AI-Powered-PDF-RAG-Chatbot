import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { chatService } from '@/services/api';
import { ChatSession } from '@/types';

export function useChats() {
  const queryClient = useQueryClient();

  const chats = useQuery({
    queryKey: ['chats'],
    queryFn: () => chatService.listChats({ page: 1, page_size: 50 }),
  });

  const createChat = useMutation({
    mutationFn: (data: { title: string; document_ids?: string[]; llm_provider?: string }) =>
      chatService.createChat(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['chats'] });
    },
  });

  const updateChat = useMutation({
    mutationFn: ({ id, data }: { id: string; data: Partial<ChatSession> }) =>
      chatService.updateChat(id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['chats'] });
    },
  });

  const deleteChat = useMutation({
    mutationFn: (chatId: string) => chatService.deleteChat(chatId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['chats'] });
    },
  });

  return {
    chats: chats.data?.sessions ?? [],
    isLoading: chats.isLoading,
    error: chats.error,
    createChat,
    updateChat,
    deleteChat,
  };
}
