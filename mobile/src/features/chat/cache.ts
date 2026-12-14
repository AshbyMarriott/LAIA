/**
 * Chat history saved on the phone, so conversations open instantly and can be read offline.
 *
 * The server is the source of truth: everything here is a copy, refreshed whenever the
 * server answers, and dropped when the server says a conversation is gone. The cache belongs
 * to one server (the host URL in Settings); pointing the app at another clears it.
 *
 * Layout under the app's document directory, which only this app can read:
 *   chat/index.json               the conversation list and the last open conversation
 *   chat/conversations/<id>.json  full conversations, at most MAX_SAVED_CONVERSATIONS
 *
 * Every function swallows storage errors: a broken cache must never break chat.
 */

import { Directory, File, Paths } from 'expo-file-system';
import { Platform } from 'react-native';

import type { ConversationDetail, ConversationSummary } from './api';

const CACHE_VERSION = 1;
// Full conversations kept on the phone, most recently active first. The list keeps more.
const MAX_SAVED_CONVERSATIONS = 30;
const MAX_LISTED_CONVERSATIONS = 200;

interface CacheIndex {
  version: number;
  server: string;
  lastOpenId: string | null;
  conversations: ConversationSummary[];
}

// The web build has no app document directory; it simply runs without a cache.
const supported = Platform.OS !== 'web';

// No server configured: nothing to cache, and nothing to wipe as another server's cache.
function enabled(server: string): boolean {
  return supported && server !== '';
}

// Conversations deleted in this session, so an open chat screen can notice its conversation
// is gone without asking the server.
const deletedIds = new Set<string>();

// Writes run one at a time, so two updates can't interleave and lose one of them.
let queue: Promise<unknown> = Promise.resolve();
function serialized<T>(task: () => Promise<T>): Promise<T> {
  const next = queue.then(task, task);
  queue = next.catch(() => undefined);
  return next;
}

function root(): Directory {
  return new Directory(Paths.document, 'chat');
}

function conversationsDir(): Directory {
  return new Directory(root(), 'conversations');
}

function indexFile(): File {
  return new File(root(), 'index.json');
}

function conversationFile(id: string): File {
  // Server ids match ^[A-Za-z0-9_-]{1,64}$, so they are safe file names.
  return new File(conversationsDir(), `${id}.json`);
}

function emptyIndex(server: string): CacheIndex {
  return { version: CACHE_VERSION, server, lastOpenId: null, conversations: [] };
}

function byNewest(a: ConversationSummary, b: ConversationSummary): number {
  return b.updated_at.localeCompare(a.updated_at) || b.id.localeCompare(a.id);
}

async function readJson<T>(file: File): Promise<T | null> {
  try {
    return file.exists ? (JSON.parse(await file.text()) as T) : null;
  } catch {
    return null;
  }
}

async function writeJson(file: File, value: unknown): Promise<void> {
  conversationsDir().create({ intermediates: true, idempotent: true });
  await file.write(JSON.stringify(value));
}

/** The index for `server`. A different server's cache is wiped. */
async function readIndex(server: string): Promise<CacheIndex> {
  const index = await readJson<CacheIndex>(indexFile());
  if (index && index.version === CACHE_VERSION && index.server === server) {
    return index;
  }
  if (index) {
    try {
      root().delete();
    } catch {
      // Nothing to clear.
    }
  }
  return emptyIndex(server);
}

/** Keep the newest conversations' files and drop the rest. */
function prune(index: CacheIndex): void {
  const keep = new Set(index.conversations.slice(0, MAX_SAVED_CONVERSATIONS).map((c) => c.id));
  if (index.lastOpenId) {
    keep.add(index.lastOpenId);
  }
  const dir = conversationsDir();
  if (!dir.exists) {
    return;
  }
  for (const entry of dir.list()) {
    if (entry instanceof File && !keep.has(entry.name.replace(/\.json$/, ''))) {
      try {
        entry.delete();
      } catch {
        // Try again next time.
      }
    }
  }
}

async function update(server: string, change: (index: CacheIndex) => void): Promise<void> {
  if (!enabled(server)) {
    return;
  }
  await serialized(async () => {
    try {
      const index = await readIndex(server);
      change(index);
      index.conversations.sort(byNewest);
      index.conversations = index.conversations.slice(0, MAX_LISTED_CONVERSATIONS);
      await writeJson(indexFile(), index);
      prune(index);
    } catch {
      // The cache is a convenience; chat works without it.
    }
  });
}

function upsertSummary(index: CacheIndex, summary: ConversationSummary): void {
  index.conversations = [
    summary,
    ...index.conversations.filter((c) => c.id !== summary.id),
  ];
}

export interface SavedChats {
  lastOpenId: string | null;
  conversations: ConversationSummary[];
}

export async function loadSavedChats(server: string): Promise<SavedChats> {
  if (!enabled(server)) {
    return { lastOpenId: null, conversations: [] };
  }
  return serialized(async () => {
    try {
      const { lastOpenId, conversations } = await readIndex(server);
      return { lastOpenId, conversations };
    } catch {
      return { lastOpenId: null, conversations: [] };
    }
  });
}

export async function loadSavedConversation(
  server: string,
  id: string,
): Promise<ConversationDetail | null> {
  if (!enabled(server)) {
    return null;
  }
  return serialized(async () => {
    try {
      const index = await readIndex(server);
      if (!index.conversations.some((c) => c.id === id) && index.lastOpenId !== id) {
        return null;
      }
      return await readJson<ConversationDetail>(conversationFile(id));
    } catch {
      return null;
    }
  });
}

/** The server's newest page of conversations replaces the saved list. */
export function saveConversationList(
  server: string,
  conversations: ConversationSummary[],
): Promise<void> {
  return update(server, (index) => {
    index.conversations = [...conversations];
  });
}

/** Save a whole conversation, as the server returned it or as the screen built it. */
export function saveConversation(server: string, conversation: ConversationDetail): Promise<void> {
  const { messages: _messages, ...summary } = conversation;
  return update(server, (index) => {
    upsertSummary(index, summary);
  }).then(() =>
    enabled(server)
      ? serialized(async () => {
          try {
            await writeJson(conversationFile(conversation.id), conversation);
          } catch {
            // See update().
          }
        })
      : undefined,
  );
}

export function setLastOpenConversation(server: string, id: string | null): Promise<void> {
  return update(server, (index) => {
    index.lastOpenId = id;
  });
}

/** Forget a conversation the server no longer has, or that the user deleted. */
export function forgetConversation(server: string, id: string): Promise<void> {
  deletedIds.add(id);
  return update(server, (index) => {
    index.conversations = index.conversations.filter((c) => c.id !== id);
    if (index.lastOpenId === id) {
      index.lastOpenId = null;
    }
  });
}

/** True if this conversation was deleted or found missing since the app started. */
export function wasForgotten(id: string): boolean {
  return deletedIds.has(id);
}
