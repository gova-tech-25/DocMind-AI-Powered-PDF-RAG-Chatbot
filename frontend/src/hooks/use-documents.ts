import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { documentService } from '@/services/api';

export function useDocuments() {
  const queryClient = useQueryClient();

  const documents = useQuery({
    queryKey: ['documents'],
    queryFn: () => documentService.listDocuments({ page: 1, page_size: 50 }),
  });

  const uploadDocument = useMutation({
    mutationFn: (file: File) => documentService.uploadDocument(file),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['documents'] });
    },
  });

  const deleteDocument = useMutation({
    mutationFn: (docId: string) => documentService.deleteDocument(docId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['documents'] });
    },
  });

  const reprocessDocument = useMutation({
    mutationFn: (docId: string) => documentService.reprocessDocument(docId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['documents'] });
    },
  });

  return {
    documents: documents.data?.items ?? [],
    isLoading: documents.isLoading,
    error: documents.error,
    uploadDocument,
    deleteDocument,
    reprocessDocument,
  };
}
