/**
 * General chat API (/api/chat and /api/chat/conversations). Types mirror
 * src/laia/chat/schemas.py on the server; they are hand-written, so update them when that
 * file changes.
 */

import type { LaiaClient } from '@/src/api/client';

export interface GeneralChatRequest {
  message: string;
  conversation_id?: string | null;
  /** Omit to use the server's CHAT_THINK. True: slower, reasons before replying. */
  think?: boolean | null;
}

export interface GeneralChatResponse {
  conversation_id: string;
  reply: string;
  /** The reply hit the server's output limit and stops mid-way. It's kept in history. */
  truncated: boolean;
  /** Stable ids of the stored user message and this reply. */
  user_message_id: string;
  message_id: string;
  /** The model's thinking, when it thought and the server stores reasoning. Untrusted text. */
  reasoning: string | null;
}

export interface ConversationSummary {
  id: string;
  /** The first message, cut short by the server. */
  title: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConversationList {
  conversations: ConversationSummary[];
  /** Pass back as `cursor` for older conversations; null on the last page. */
  next_cursor: string | null;
}

export interface StoredMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  reasoning: string | null;
  truncated: boolean;
  /** The model that wrote an assistant reply; null for user messages. */
  model: string | null;
  created_at: string;
}

export interface ConversationDetail extends ConversationSummary {
  messages: StoredMessage[];
}

export function sendGeneralChat(
  client: LaiaClient,
  body: GeneralChatRequest,
  signal?: AbortSignal,
): Promise<GeneralChatResponse> {
  return client.post<GeneralChatResponse>('/api/chat', body, signal);
}

export function listConversations(
  client: LaiaClient,
  options: { limit?: number; cursor?: string | null } = {},
  signal?: AbortSignal,
): Promise<ConversationList> {
  const query = new URLSearchParams();
  if (options.limit != null) {
    query.set('limit', String(options.limit));
  }
  if (options.cursor) {
    query.set('cursor', options.cursor);
  }
  const qs = query.toString();
  return client.get<ConversationList>(`/api/chat/conversations${qs ? `?${qs}` : ''}`, signal);
}

export function getConversation(
  client: LaiaClient,
  id: string,
  signal?: AbortSignal,
): Promise<ConversationDetail> {
  return client.get<ConversationDetail>(
    `/api/chat/conversations/${encodeURIComponent(id)}`,
    signal,
  );
}

export function deleteConversation(
  client: LaiaClient,
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  return client.delete(`/api/chat/conversations/${encodeURIComponent(id)}`, signal);
}
