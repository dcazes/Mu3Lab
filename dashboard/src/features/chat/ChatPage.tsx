import { MessageSquare } from 'lucide-react';
import { toast } from 'sonner';
import { useEffect, useRef, useState } from 'react';
import { LinkButton } from '../../components/Button';
import { EmptyState } from '../../components/Layout';
import type { AiModels } from '../../api/models';
import { CHAT_QUESTION } from '../../lib/chatQuestion';
import { useApi } from '../../lib/useApi';
import { useDashboard } from '../../state/dashboard';

function expectedMcp(): { name: string; serviceId: string } | null {
  try {
    const value = JSON.parse(window.sessionStorage.getItem('mu3lab.expectedMcp') || 'null');
    return value && typeof value.name === 'string' && typeof value.serviceId === 'string' ? value : null;
  } catch {
    return null;
  }
}

/** A question someone asked on Home and took on to chat (the Ask widget), read once. */
function takeQuestion(): string {
  try {
    const value = window.sessionStorage.getItem(CHAT_QUESTION) || '';
    window.sessionStorage.removeItem(CHAT_QUESTION);
    return value;
  } catch {
    return '';
  }
}

/** Where messages go, said as each visit opens (R31); a toast so it never shrinks the chat. */
function useWhereChatRuns() {
  const { data } = useApi<AiModels>('/api/v1/ai/models');
  const said = useRef(false);
  useEffect(() => {
    if (!data || said.current) return;
    said.current = true;
    const local = data.chat_models.find((model) => model.id === data.settings.chat_model);
    toast.info(
      data.settings.privacy === 'local_only'
        ? `Local only: every chat runs on this server${local ? ` with ${local.name}` : ''}.`
        : local
          ? `“Mu3Lab chat” sends messages to outside AI providers. Choose “${local.name} (private, on this server)” to keep a chat here.`
          : '“Mu3Lab chat” sends messages, and anything an assistant includes, to outside AI providers.',
      // Long enough to read; the local-only note is short.
      { id: 'chat-privacy', duration: data.settings.privacy === 'local_only' ? undefined : 15000 },
    );
  }, [data]);
}

export function ChatPage() {
  const { data } = useDashboard();
  const status = data.chat;
  const [expected] = useState(expectedMcp);
  const [question] = useState(takeQuestion);
  useWhereChatRuns();
  // An app that was just connected says so once, then the note is spent.
  const announced = useRef(false);
  useEffect(() => {
    if (!expected || announced.current) return;
    announced.current = true;
    const item = status.assistants?.find((entry) => entry.id === expected.serviceId);
    if (!item || item.status === 'ready') toast.success(`${expected.name} is now available in chat.`);
    else toast.info(`${expected.name}: ${item.detail}`);
    window.sessionStorage.removeItem('mu3lab.expectedMcp');
  }, [expected, status.assistants]);
  const frameUrl =
    question && status.prompt_url ? status.prompt_url.replace('{question}', encodeURIComponent(question)) : status.url;
  if (!status.ready || !status.url)
    return (
      <div className="page">
        <EmptyState
          page
          icon={MessageSquare}
          title="Chat isn’t ready yet"
          action={
            status.app_id && <LinkButton to={`/apps/${status.app_id}`}>Open {status.app_name || 'chat'}</LinkButton>
          }
        >
          {status.app_name || 'Chat'} is stopped or still starting.
        </EmptyState>
      </div>
    );
  return (
    <div className="chat">
      <h1 className="sr-only">Chat</h1>
      <iframe title="Mu3Lab chat" src={frameUrl} allow="clipboard-read; clipboard-write; microphone" />
    </div>
  );
}
