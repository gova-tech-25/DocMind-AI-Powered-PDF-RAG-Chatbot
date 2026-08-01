import { useEffect, useRef } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { useChats } from '@/hooks/use-chats';
import { useMessages } from '@/hooks/use-messages';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Spinner } from '@/components/ui/spinner';
import { Badge } from '@/components/ui/badge';
import { Send, Square, Plus, FileText } from 'lucide-react';
import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

export function ChatPage() {
  const { chatId } = useParams();
  const navigate = useNavigate();
  const { createChat } = useChats();
  const { messages, sendMessage, isStreaming, streamedContent } = useMessages(chatId || null);
  const [input, setInput] = useState('');
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, streamedContent]);

  const handleSend = async () => {
    if (!input.trim() || isStreaming) return;

    let activeChatId = chatId;

    if (!activeChatId) {
      const newChat = await createChat.mutateAsync({ title: input.slice(0, 50) });
      activeChatId = newChat.id;
      navigate(`/chat/${activeChatId}`, { replace: true });
    }

    const message = input;
    setInput('');

    try {
      await sendMessage.mutateAsync({ message });
    } catch (err) {
      console.error('Failed to send message:', err);
    }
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
            {messages.map((msg: any) => (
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
                    <div className="prose prose-sm dark:prose-invert max-w-none">
                      <ReactMarkdown remarkPlugins={[remarkGfm]}>
                        {msg.content}
                      </ReactMarkdown>
                    </div>
                  ) : (
                    <p className="text-sm whitespace-pre-wrap">{msg.content}</p>
                  )}

                  {msg.sources && msg.sources.length > 0 && (
                    <div className="mt-2 pt-2 border-t border-border/50">
                      <p className="text-xs font-medium mb-1 opacity-70">Sources:</p>
                      <div className="flex flex-wrap gap-1">
                        {msg.sources.map((source: any, i: number) => (
                          <Badge key={i} variant="outline" className="text-xs">
                            {source.file} p.{source.page}
                          </Badge>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            ))}

            {isStreaming && streamedContent && (
              <div className="flex justify-start">
                <div className="max-w-[80%] rounded-lg px-4 py-3 bg-secondary">
                  <div className="prose prose-sm dark:prose-invert max-w-none">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>
                      {streamedContent}
                    </ReactMarkdown>
                  </div>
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
                onClick={isStreaming ? undefined : handleSend}
                disabled={!input.trim() || isStreaming}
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
