import { useCallback, useState } from 'react';
import { useDocuments } from '@/hooks/use-documents';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Spinner } from '@/components/ui/spinner';
import { Upload, Trash2, RefreshCw, FileText } from 'lucide-react';
import { formatFileSize, formatDate } from '@/lib/utils';
import toast from 'react-hot-toast';

export function DocumentsPage() {
  const { documents, isLoading, uploadDocument, deleteDocument, reprocessDocument } = useDocuments();
  const [isUploading, setIsUploading] = useState(false);

  const handleUpload = useCallback(async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files?.length) return;

    setIsUploading(true);
    try {
      for (const file of Array.from(files)) {
        await uploadDocument.mutateAsync(file);
      }
      toast.success(`${files.length} file(s) uploaded`);
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Upload failed');
    } finally {
      setIsUploading(false);
      e.target.value = '';
    }
  }, [uploadDocument]);

  const handleDelete = async (docId: string, filename: string) => {
    if (confirm(`Delete "${filename}"?`)) {
      try {
        await deleteDocument.mutateAsync(docId);
        toast.success('Document deleted');
      } catch {
        toast.error('Failed to delete document');
      }
    }
  };

  const handleReprocess = async (docId: string) => {
    try {
      await reprocessDocument.mutateAsync(docId);
      toast.success('Reprocessing started');
    } catch {
      toast.error('Failed to reprocess');
    }
  };

  const statusColor = {
    uploading: 'warning',
    processing: 'warning',
    ready: 'success',
    error: 'destructive',
  } as const;

  return (
    <div className="p-6 max-w-4xl mx-auto space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold">Documents</h1>
          <p className="text-muted-foreground">Manage your uploaded PDF documents</p>
        </div>

        <label>
          <Button disabled={isUploading}>
            {isUploading ? <Spinner size={16} className="mr-2" /> : <Upload size={16} className="mr-2" />}
            Upload PDF
          </Button>
          <input
            type="file"
            accept=".pdf"
            multiple
            className="hidden"
            onChange={handleUpload}
          />
        </label>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-12">
          <Spinner size={32} />
        </div>
      ) : documents.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center py-12">
            <FileText size={48} className="text-muted-foreground mb-4" />
            <p className="text-muted-foreground">No documents uploaded yet</p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {documents.map((doc: any) => (
            <Card key={doc.id}>
              <CardContent className="flex items-center gap-4 p-4">
                <FileText size={24} className="text-muted-foreground shrink-0" />

                <div className="flex-1 min-w-0">
                  <p className="font-medium truncate">{doc.original_filename}</p>
                  <p className="text-sm text-muted-foreground">
                    {formatFileSize(doc.file_size)} • {doc.page_count} pages • {doc.chunk_count} chunks
                  </p>
                </div>

                <Badge variant={statusColor[doc.status as keyof typeof statusColor]}>
                  {doc.status}
                </Badge>

                <span className="text-xs text-muted-foreground hidden md:inline">
                  {formatDate(doc.created_at)}
                </span>

                <div className="flex gap-1">
                  {doc.status === 'error' && (
                    <Button
                      variant="ghost"
                      size="icon"
                      onClick={() => handleReprocess(doc.id)}
                    >
                      <RefreshCw size={16} />
                    </Button>
                  )}
                  <Button
                    variant="ghost"
                    size="icon"
                    onClick={() => handleDelete(doc.id, doc.original_filename)}
                  >
                    <Trash2 size={16} className="text-red-500" />
                  </Button>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
