import { useEffect, useRef } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { useChats } from '@/hooks/use-chats';
import { useMessages } from '@/hooks/use-messages';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Spinner } from '@/components/ui/spinner';
import { Badge } from '@/components/ui/badge';
import type { Source } from '@/types';
import { Send, Square, Plus, FileText } from 'lucide-react';
import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

function Answer({ text, sources, provisional = false }: { text: string; sources?: Source[]; provisional?: boolean }) {
  return (
    <>
      {provisional && <p className="mb-1 text-xs opacity-70">Generating - provisional text</p>}
      <div className="prose prose-sm dark:prose-invert max-w-none">
        <ReactMarkdown remarkPlugins={[remarkGfm]} disallowedElements={provisional ? ['img', 'a'] : undefined} unwrapDisallowed>
          {text}
        </ReactMarkdown>
      </div>
      {!!sources?.length && (
        <div className="mt-2 pt-2 border-t border-border/50">
          <p className="text-xs font-medium mb-1 opacity-70" title="Saved citations can refer to PDFs that have since been deleted.">Sources:</p>
          <div className="flex flex-wrap gap-1">
            {sources.map((source, i) => (
              <Badge key={source.source_id ?? i} variant="outline" className="text-xs" title={source.excerpt || undefined}>
                {source.source_id && ('[' + source.source_id + '] ')}{source.file} p.{source.page}
              </Badge>
            ))}
          </div>
        </div>
      )}
    </>
  );
}

export function ChatPage() {
  const { chatId } = useParams();
  const navigate = useNavigate();
  const { createChat } = useChats();
  const { messages, sendMessage, stream, stopStreaming, retryStream, error, refetch } = useMessages(chatId || null);
  const isStreaming = stream?.status === 'streaming';
  const streamedContent = isStreaming ? stream.text : '';
  const completed = stream?.status === 'complete' &&
    !messages.some((message) => message.id === stream.result.message_id) ? stream.result : null;
  const [input, setInput] = useState('');
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, streamedContent, completed]);

  const handleSend = () => {
    if (!chatId || !input.trim() || isStreaming) return;
    sendMessage(input);
    setInput('');
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  return (
    <div className="flex flex-col h-full">
      {!chatId ? (
        <div className="flex flex-col items-center justify-center h-full px-4 text-center">
          <div className="max-w-md space-y-4">
            <div className="w-16 h-16 rounded-full bg-secondary flex items-center justify-center mx-auto">
              <FileText size={32} className="text-muted-foreground" />
            </div>
            <h1 className="text-2xl font-bold">DocMind</h1>
            <p className="text-muted-foreground">
              Upload PDFs and ask questions about your documents.
              Start a new chat to begin.
            </p>
            <Button onClick={async () => {
              const chat = await createChat.mutateAsync({ title: 'New Chat' });
              navigate(`/chat/${chat.id}`);
            }}>
              <Plus size={18} className="mr-2" />
              New Chat
            </Button>
          </div>
        </div>
      ) : (
        <>
          <div className="flex-1 overflow-y-auto p-4 space-y-4">
            {error ? (
              <div className="rounded-lg border border-destructive/40 bg-destructive/5 p-4 text-center">
                <p className="text-sm text-destructive">
                  Failed to load messages. Please try again.
                </p>
                <Button variant="outline" size="sm" className="mt-2" onClick={() => refetch()}>
                  Retry
                </Button>
              </div>
            ) : (
              messages.map((msg) => (
              <div
                key={msg.id}
                className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}
              >
                <div
                  className={`max-w-[80%] rounded-lg px-4 py-3 ${
                    msg.role === 'user'
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-secondary'
                  }`}
                >
                  {msg.role === 'assistant' ? (
                    <Answer text={msg.content} sources={msg.sources} />
                  ) : (
                    <p className="text-sm whitespace-pre-wrap">{msg.content}</p>
                  )}

                </div>
              </div>
              ))
            )}

            {isStreaming && streamedContent && (
              <div className="flex justify-start">
                <div className="max-w-[80%] rounded-lg px-4 py-3 bg-secondary">
                  <Answer text={streamedContent} provisional />
                </div>
              </div>
            )}

            {isStreaming && !streamedContent && (
              <div className="flex justify-start">
                <div className="rounded-lg px-4 py-3 bg-secondary">
                  <Spinner size={16} />
                </div>
              </div>
            )}

            {completed && (
              <div className="max-w-[80%] rounded-lg px-4 py-3 bg-secondary">
                <Answer text={completed.answer} sources={completed.sources} />
              </div>
            )}
            {stream?.status === 'cancelled' && <p role="status" className="text-sm">Generation stopped.</p>}
            {stream?.status === 'failed' && (
              <div role="alert" className="text-sm text-destructive">
                <p>{stream.error}</p>
                <Button variant="outline" size="sm" onClick={retryStream}>Retry answer</Button>
              </div>
            )}

            <div ref={messagesEndRef} />
          </div>

          <div className="border-t p-4">
            <div className="flex gap-2 max-w-3xl mx-auto">
              <Textarea
                ref={textareaRef}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="Ask about your documents..."
                className="min-h-[44px] max-h-32 resize-none"
                rows={1}
              />
              <Button
                size="icon"
                aria-label={isStreaming ? 'Stop streaming' : 'Send message'}
                onClick={isStreaming ? stopStreaming : handleSend}
                disabled={!isStreaming && !input.trim()}
              >
                {isStreaming ? <Square size={18} /> : <Send size={18} />}
              </Button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
