/**
 * General chat API (POST /api/chat). Types mirror src/laia/chat/schemas.py on the server;
 * they are hand-written, so update them when that file changes.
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
}

export function sendGeneralChat(
  client: LaiaClient,
  body: GeneralChatRequest,
  signal?: AbortSignal,
): Promise<GeneralChatResponse> {
  return client.post<GeneralChatResponse>('/api/chat', body, signal);
}
