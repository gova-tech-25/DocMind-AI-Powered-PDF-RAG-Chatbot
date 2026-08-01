import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useChats } from '@/hooks/use-chats';
import { Button } from '@/components/ui/button';
import { Plus, MessageSquare, Trash2, FileText, Settings } from 'lucide-react';
import { cn } from '@/lib/utils';
import { formatDate } from '@/lib/utils';

interface SidebarProps {
  isOpen: boolean;
  onClose: () => void;
}

export function Sidebar({ isOpen, onClose }: SidebarProps) {
  const { chats, createChat, deleteChat } = useChats();
  const navigate = useNavigate();
  const { chatId } = useParams();
  const [isCreating, setIsCreating] = useState(false);

  const handleNewChat = async () => {
    setIsCreating(true);
    try {
      const newChat = await createChat.mutateAsync({ title: 'New Chat' });
      navigate(`/chat/${newChat.id}`);
    } finally {
      setIsCreating(false);
    }
  };

  const handleDeleteChat = async (e: React.MouseEvent, id: string) => {
    e.stopPropagation();
    if (confirm('Delete this chat?')) {
      await deleteChat.mutateAsync(id);
      if (chatId === id) navigate('/chat');
    }
  };

  return (
    <>
      {isOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/50 md:hidden"
          onClick={onClose}
        />
      )}

      <aside
        className={cn(
          'fixed inset-y-0 left-0 z-40 w-72 border-r bg-background transition-transform md:relative md:translate-x-0',
          isOpen ? 'translate-x-0' : '-translate-x-full'
        )}
      >
        <div className="flex h-full flex-col">
          <div className="p-4 space-y-2">
            <Button
              onClick={handleNewChat}
              disabled={isCreating}
              className="w-full justify-start gap-2"
            >
              <Plus size={18} />
              New Chat
            </Button>
          </div>

          <nav className="flex-1 overflow-y-auto px-3 space-y-1 scrollbar-thin">
            {chats.map((chat: any) => (
              <div
                key={chat.id}
                onClick={() => {
                  navigate(`/chat/${chat.id}`);
                  onClose();
                }}
                className={cn(
                  'flex items-center gap-2 rounded-md px-3 py-2 text-sm cursor-pointer hover:bg-secondary group',
                  chatId === chat.id && 'bg-secondary'
                )}
              >
                <MessageSquare size={16} className="shrink-0 text-muted-foreground" />
                <span className="flex-1 truncate">{chat.title}</span>
                <span className="text-xs text-muted-foreground hidden group-hover:inline">
                  {formatDate(chat.updated_at)}
                </span>
                <button
                  onClick={(e) => handleDeleteChat(e, chat.id)}
                  className="opacity-0 group-hover:opacity-100 transition-opacity"
                >
                  <Trash2 size={14} className="text-muted-foreground hover:text-red-500" />
                </button>
              </div>
            ))}

            {chats.length === 0 && (
              <p className="text-sm text-muted-foreground text-center py-4">
                No chats yet
              </p>
            )}
          </nav>

          <div className="border-t p-3 space-y-1">
            <button
              onClick={() => { navigate('/documents'); onClose(); }}
              className="flex items-center gap-2 rounded-md px-3 py-2 text-sm w-full hover:bg-secondary"
            >
              <FileText size={16} />
              Documents
            </button>
            <button
              onClick={() => { navigate('/settings'); onClose(); }}
              className="flex items-center gap-2 rounded-md px-3 py-2 text-sm w-full hover:bg-secondary"
            >
              <Settings size={16} />
              Settings
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}
