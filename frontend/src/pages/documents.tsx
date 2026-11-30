import { useRef, useState } from 'react';
import { useAuth } from '@/contexts/auth-context';
import { useDocuments } from '@/hooks/use-documents';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Spinner } from '@/components/ui/spinner';
import { Upload, Trash2, RefreshCw, FileText } from 'lucide-react';
import { formatFileSize, formatDate } from '@/lib/utils';
import { apiClient, documentError } from '@/services/api';
import type { DocumentMeta, DocumentUploadOutcome } from '@/types';
import toast from 'react-hot-toast';

const statusStyle = {
  uploading: { label: 'Uploading', color: 'warning' },
  processing: { label: 'Processing', color: 'warning' },
  ready: { label: 'Ready', color: 'success' },
  error: { label: 'Processing failed', color: 'destructive' },
  deleting: { label: 'Deletion pending', color: 'warning' },
} as const;

type UploadResult = { file: File; outcome: DocumentUploadOutcome };

export function DocumentsPage() {
  const { user } = useAuth();
  return <DocumentManager key={user?.id} />;
}

function DocumentManager() {
  const { documents, isLoading, error, refetch, uploadDocument, uploadDocuments, deleteDocument, reprocessDocument } = useDocuments();
  const [results, setResults] = useState<UploadResult[]>([]);
  const [active, setActive] = useState<{ id: string; action: 'reprocess' | 'delete' } | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const isUploading = uploadDocument.isPending || uploadDocuments.isPending;

  async function runUpload(files: File[], retryIndex?: number) {
    const session = apiClient.getSessionId();
    let outcomes: DocumentUploadOutcome[];
    try {
      if (files.length === 1) {
        const document = await uploadDocument.mutateAsync(files[0]);
        outcomes = [{
          original_filename: document.original_filename, document_id: document.id, status: document.status, success: true,
        }];
      } else {
        ({ outcomes } = await uploadDocuments.mutateAsync(files));
      }
    } catch (failure) {
      const problem = documentError(failure);
      outcomes = files.map((file) => ({
        original_filename: file.name,
        document_id: problem.documentId,
        status: problem.documentId ? 'error' : 'rejected',
        success: false,
        error_code: problem.code,
        error_message: problem.message,
      }));
    }

    if (session !== apiClient.getSessionId()) return;
    const completed = outcomes.map((outcome, index) => ({ file: files[index], outcome }));
    setResults((previous) => retryIndex === undefined ? completed :
      previous.map((result, index) => index === retryIndex ? completed[0] : result));
  }

  async function handleAction(doc: DocumentMeta, action: 'delete' | 'reprocess') {
    const message = action === 'delete'
      ? 'Delete "' + doc.original_filename + '"? Existing chat citations will be kept.'
      : 'Reprocess "' + doc.original_filename + '"? It will be unavailable in search until its index is verified.';
    if (active || !window.confirm(message)) return;

    const session = apiClient.getSessionId();
    setActive({ id: doc.id, action });
    try {
      if (action === 'delete') {
        await deleteDocument.mutateAsync(doc.id);
      } else {
        await reprocessDocument.mutateAsync(doc.id);
      }
      if (session === apiClient.getSessionId()) {
        setResults((previous) => action === 'delete'
          ? previous.filter(({ outcome }) => outcome.document_id !== doc.id)
          : previous.map((result) => result.outcome.document_id !== doc.id ? result : ({
            ...result,
            outcome: { ...result.outcome, status: 'ready', success: true, error_code: null, error_message: null },
          })));
        toast.success(action === 'delete' ? 'Document deleted' : 'Document reprocessed and ready');
      }
    } catch (failure) {
      if (session === apiClient.getSessionId()) toast.error(documentError(failure).message);
    } finally {
      if (session === apiClient.getSessionId()) setActive(null);
    }
  }

  return (
    <div className="p-6 max-w-4xl mx-auto space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold">Documents</h1>
          <p className="text-muted-foreground">Manage your uploaded PDF documents</p>
        </div>

        <div>
          <Button disabled={isUploading} onClick={() => picker.current?.click()}>
            {isUploading ? <Spinner size={16} className="mr-2" /> : <Upload size={16} className="mr-2" />}
            {isUploading ? 'Processing upload' : 'Upload PDF'}
          </Button>
          <input
            ref={picker} type="file" accept=".pdf" multiple className="hidden" disabled={isUploading}
            aria-label="Select PDF files"
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              event.target.value = '';
              if (files.length) void runUpload(files);
            }}
          />
        </div>
      </div>

      {results.length > 0 && (
        <Card>
          <CardContent className="p-4">
            <h2 className="text-sm font-semibold">Upload results</h2>
            <ul className="mt-2 space-y-2 text-sm" aria-live="polite">
              {results.map(({ file, outcome }, index) => (
                <li key={index} className="flex items-center justify-between gap-2">
                  <div>
                    <p className="break-words">{outcome.original_filename}</p>
                    <p className={outcome.success ? 'text-muted-foreground' : 'text-destructive'}>
                      {outcome.success ? 'Ready' : outcome.error_message}
                    </p>
                  </div>
                  {outcome.error_code === 'upload_failed' && !outcome.document_id && (
                    <Button size="sm" variant="outline" disabled={isUploading} onClick={() => void runUpload([file], index)}>
                      Retry upload
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {isLoading ? (
        <div className="flex justify-center py-12">
          <Spinner size={32} />
        </div>
      ) : error ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center gap-3 py-12">
            <p className="text-sm text-red-500">Failed to load documents.</p>
            <Button variant="outline" onClick={() => refetch()}>Retry</Button>
          </CardContent>
        </Card>
      ) : documents.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center py-12">
            <FileText size={48} className="text-muted-foreground mb-4" />
            <p className="text-muted-foreground">No documents uploaded yet</p>
          </CardContent>
        </Card>
      ) : (
        <section aria-label="Saved documents" className="space-y-3">
          {documents.map((doc) => (
            <Card key={doc.id}>
              <CardContent className="flex flex-wrap items-center gap-4 p-4">
                <FileText size={24} className="text-muted-foreground shrink-0" />
                <div className="flex-1 min-w-0">
                  <p className="font-medium truncate">{doc.original_filename}</p>
                  <p className="text-sm text-muted-foreground">
                    {formatFileSize(doc.file_size)} · {doc.page_count} pages · {doc.chunk_count} chunks
                  </p>
                  {doc.error_message && <p className="text-sm text-destructive">{doc.error_message}</p>}
                </div>
                <Badge variant={statusStyle[doc.status].color}>
                  {active?.id === doc.id
                    ? active.action === 'delete' ? 'Deleting' : 'Reprocessing'
                    : statusStyle[doc.status].label}
                </Badge>
                <span className="text-xs text-muted-foreground hidden md:inline">
                  {formatDate(doc.created_at)}
                </span>
                <div className="flex gap-1">
                  {doc.status !== 'deleting' && (
                    <Button variant="ghost" size="icon" disabled={!!active}
                      aria-label={(doc.status === 'ready' ? 'Reprocess ' : 'Retry processing ') + doc.original_filename}
                      onClick={() => void handleAction(doc, 'reprocess')}>
                      <RefreshCw size={16} />
                    </Button>
                  )}
                  <Button variant="ghost" size="icon" disabled={!!active}
                    aria-label={(doc.status === 'deleting' ? 'Retry deletion of ' : 'Delete ') + doc.original_filename}
                    onClick={() => void handleAction(doc, 'delete')}>
                    <Trash2 size={16} className="text-red-500" />
                  </Button>
                </div>
              </CardContent>
            </Card>
          ))}
        </section>
      )}
    </div>
  );
}
