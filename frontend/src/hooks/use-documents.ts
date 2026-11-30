import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useAuth } from '@/contexts/auth-context';
import { apiClient, documentService } from '@/services/api';

export function useDocuments() {
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const sessionId = user ? apiClient.getSessionId() : null;
  const documents = useQuery({
    queryKey: ['documents', sessionId],
    queryFn: () => documentService.listDocuments({ page: 1, page_size: 50 }),
    enabled: !!sessionId,
    refetchInterval: ({ state }) => state.data?.documents.some((doc) =>
      doc.status === 'uploading' || doc.status === 'processing' || (doc.status === 'deleting' && !doc.error_code)
    ) ? 3000 : false,
  });

  const refreshAfterMutation = {
    onMutate: () => sessionId,
    onSettled: (_result: unknown, _error: unknown, _input: unknown, mutationSession?: string | null) => {
      if (mutationSession && mutationSession === apiClient.getSessionId()) {
        void queryClient.invalidateQueries({ queryKey: ['documents', mutationSession] });
      }
    },
  };

  const uploadDocument = useMutation({
    mutationFn: (file: File) => documentService.uploadDocument(file),
    ...refreshAfterMutation,
  });
  const uploadDocuments = useMutation({
    mutationFn: (files: File[]) => documentService.uploadDocuments(files),
    ...refreshAfterMutation,
  });
  const deleteDocument = useMutation({
    mutationFn: (docId: string) => documentService.deleteDocument(docId),
    ...refreshAfterMutation,
  });
  const reprocessDocument = useMutation({
    mutationFn: (docId: string) => documentService.reprocessDocument(docId),
    ...refreshAfterMutation,
  });

  return {
    documents: documents.data?.documents ?? [],
    isLoading: documents.isLoading,
    error: documents.error,
    refetch: documents.refetch,
    uploadDocument,
    uploadDocuments,
    deleteDocument,
    reprocessDocument,
  };
}
