/**
 * General chat with the local model. Separate from the calendar Assistant tab: it never
 * changes events, and the two screens share only the client, theme and bubble components.
 *
 * The server keeps every conversation (Postgres) and is the source of truth. The phone saves
 * copies (cache.ts) so the last conversation reopens at launch, and History can show chats
 * offline. "New chat" starts a fresh conversation_id; History opens an older one.
 */

import { router, useFocusEffect, useLocalSearchParams } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  FlatList,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from 'react-native';

import { describeError, LaiaApiError } from '@/src/api/errors';
import { MessageBubble, type ChatMessage } from '@/src/components/MessageBubble';
import { ThinkingIndicator } from '@/src/components/PendingActions';
import { useSettings } from '@/src/context/SettingsContext';
import { colors } from '@/src/theme/colors';

import { type ConversationDetail, getConversation, sendGeneralChat } from './api';
import {
  forgetConversation,
  loadSavedChats,
  loadSavedConversation,
  saveConversation,
  setLastOpenConversation,
  wasForgotten,
} from './cache';
import { MarkdownReply } from './MarkdownReply';
import { ReplyActions } from './ReplyActions';

interface Message extends ChatMessage {
  truncated?: boolean;
  reasoning?: string | null;
  /** A reply from the model, as opposed to the welcome text: gets Copy and View reasoning. */
  fromModel?: boolean;
}

const WELCOME =
  "Ask me anything. I run on your own machine, and this chat doesn't touch your calendar.";
// What "Continue" sends. The cut-off reply is in the server's history, so the model sees it.
const CONTINUE_MESSAGE = 'Continue from exactly where you stopped.';
// Matches the server's titles (laia/chat/store.py make_title) until the next refresh.
const TITLE_MAX_CHARS = 80;

let messageSeq = 0;
function nextId(prefix: string): string {
  messageSeq += 1;
  return `${prefix}-${Date.now()}-${messageSeq}`;
}

function welcome(): Message[] {
  return [{ id: nextId('assistant'), role: 'assistant', text: WELCOME }];
}

function systemMessage(text: string): Message {
  return { id: nextId('system'), role: 'system', text };
}

function makeTitle(message: string): string {
  const collapsed = message.split(/\s+/).filter(Boolean).join(' ');
  return collapsed.length <= TITLE_MAX_CHARS
    ? collapsed
    : `${collapsed.slice(0, TITLE_MAX_CHARS - 1).trimEnd()}…`;
}

function toMessages(detail: ConversationDetail): Message[] {
  if (detail.messages.length === 0) {
    return welcome();
  }
  return detail.messages.map((m) => ({
    id: m.id,
    role: m.role,
    text: m.role === 'user' && m.content === CONTINUE_MESSAGE ? 'Continue' : m.content,
    truncated: m.truncated,
    reasoning: m.reasoning,
    fromModel: m.role === 'assistant',
  }));
}

export function ChatScreen() {
  const { client, settings } = useSettings();
  const server = settings?.baseUrl ?? '';
  const { open } = useLocalSearchParams<{ open?: string }>();
  const [messages, setMessages] = useState<Message[]>(welcome);
  const [draft, setDraft] = useState('');
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [think, setThink] = useState(false);
  const [sending, setSending] = useState(false);
  const [loading, setLoading] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const listRef = useRef<FlatList<Message>>(null);
  // The open conversation as stored, kept up to date so each exchange can be saved whole.
  const detailRef = useRef<ConversationDetail | null>(null);
  // Bumped by anything that changes which conversation is shown, so a slow load that
  // finishes later can't replace it.
  const viewSeq = useRef(0);
  // Set once the user picks or starts a conversation, so the launch restore stands down.
  const userChose = useRef(false);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const showConversation = useCallback((detail: ConversationDetail) => {
    detailRef.current = detail;
    setConversationId(detail.id);
    setMessages(toMessages(detail));
  }, []);

  const startNewChat = useCallback(() => {
    viewSeq.current += 1;
    abortRef.current?.abort();
    detailRef.current = null;
    setConversationId(null);
    setSending(false);
    setLoading(false);
    setMessages(welcome());
  }, []);

  const openConversation = useCallback(
    async (id: string) => {
      if (!client) {
        return;
      }
      const seq = ++viewSeq.current;
      const saved = await loadSavedConversation(server, id);
      if (seq !== viewSeq.current) {
        return;
      }
      if (saved) {
        showConversation(saved);
      } else {
        detailRef.current = null;
        setConversationId(id);
        setMessages([]);
      }
      setLoading(true);
      void setLastOpenConversation(server, id);
      try {
        const fresh = await getConversation(client, id);
        if (seq !== viewSeq.current) {
          return;
        }
        showConversation(fresh);
        void saveConversation(server, fresh);
      } catch (err) {
        if (seq !== viewSeq.current) {
          return;
        }
        if (err instanceof LaiaApiError && err.status === 404) {
          void forgetConversation(server, id);
          startNewChat();
          setMessages((prev) => [
            ...prev,
            systemMessage('That conversation is no longer on the server.'),
          ]);
          return;
        }
        setMessages((prev) => [
          ...prev,
          systemMessage(
            saved
              ? `Showing the copy saved on this phone. ${describeError(err)}`
              : describeError(err),
          ),
        ]);
      } finally {
        if (seq === viewSeq.current) {
          setLoading(false);
        }
      }
    },
    [client, server, showConversation, startNewChat],
  );

  // At launch, reopen the conversation that was open last time.
  useEffect(() => {
    if (!client || !server) {
      return;
    }
    let active = true;
    void (async () => {
      const saved = await loadSavedChats(server);
      if (active && !userChose.current && saved.lastOpenId) {
        await openConversation(saved.lastOpenId);
      }
    })();
    return () => {
      active = false;
    };
    // Once per server: later changes to openConversation must not reopen anything.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, server]);

  // History passes the conversation to open as ?open=<id>.
  useEffect(() => {
    if (!open) {
      return;
    }
    userChose.current = true;
    void openConversation(open);
    router.setParams({ open: undefined });
  }, [open, openConversation]);

  // A conversation deleted in History while open here: start a new chat instead.
  useFocusEffect(
    useCallback(() => {
      if (conversationId && wasForgotten(conversationId)) {
        startNewChat();
      }
    }, [conversationId, startNewChat]),
  );

  const recordExchange = useCallback(
    (sent: string, response: Awaited<ReturnType<typeof sendGeneralChat>>) => {
      const now = new Date().toISOString();
      const previous =
        detailRef.current?.id === response.conversation_id ? detailRef.current : null;
      const detail: ConversationDetail = {
        id: response.conversation_id,
        title: previous?.title ?? makeTitle(sent),
        created_at: previous?.created_at ?? now,
        updated_at: now,
        messages: [
          ...(previous?.messages ?? []),
          {
            id: response.user_message_id,
            role: 'user',
            content: sent,
            reasoning: null,
            truncated: false,
            model: null,
            created_at: now,
          },
          {
            id: response.message_id,
            role: 'assistant',
            content: response.reply,
            reasoning: response.reasoning,
            truncated: response.truncated,
            model: null,
            created_at: now,
          },
        ],
      };
      detailRef.current = detail;
      void saveConversation(server, detail);
      void setLastOpenConversation(server, detail.id);
    },
    [server],
  );

  const send = useCallback(
    async (text: string, shown: string = text) => {
      const trimmed = text.trim();
      if (!client || sending || loading || !trimmed) {
        return;
      }

      userChose.current = true;
      const seq = ++viewSeq.current;
      setDraft('');
      setMessages((prev) => [...prev, { id: nextId('user'), role: 'user', text: shown }]);
      setSending(true);

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      try {
        const response = await sendGeneralChat(
          client,
          { message: trimmed, conversation_id: conversationId, think },
          controller.signal,
        );
        if (seq !== viewSeq.current) {
          return;
        }
        recordExchange(trimmed, response);
        setConversationId(response.conversation_id);
        setMessages((prev) => [
          ...prev,
          {
            id: response.message_id,
            role: 'assistant',
            text: response.reply,
            truncated: response.truncated,
            reasoning: response.reasoning,
            fromModel: true,
          },
        ]);
      } catch (err) {
        if (seq !== viewSeq.current) {
          return;
        }
        const cancelled = err instanceof Error && err.name === 'AbortError';
        setMessages((prev) => [
          ...prev,
          // The server doesn't stop when the phone gives up, so it may still finish the
          // reply and keep it in this conversation's history.
          systemMessage(
            cancelled
              ? 'Cancelled. The server may still finish that reply and keep it in history.'
              : describeError(err),
          ),
        ]);
      } finally {
        if (seq === viewSeq.current) {
          setSending(false);
          abortRef.current = null;
        }
      }
    },
    [client, conversationId, loading, recordExchange, sending, think],
  );

  function onNewChat() {
    userChose.current = true;
    startNewChat();
    void setLastOpenConversation(server, null);
  }

  if (!client) {
    return (
      <View style={styles.center}>
        <Text style={styles.missing}>Configure the host URL and API key in Settings.</Text>
      </View>
    );
  }

  const last = messages[messages.length - 1];

  return (
    <KeyboardAvoidingView
      style={styles.flex}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      keyboardVerticalOffset={88}
    >
      <View style={styles.toolbar}>
        <View style={styles.toolbarGroup}>
          <Pressable onPress={onNewChat} style={styles.toolbarBtn}>
            <Text style={styles.toolbarText}>New chat</Text>
          </Pressable>
          {!sending ? (
            <Pressable onPress={() => router.push('/chat-history')} style={styles.toolbarBtn}>
              <Text style={styles.toolbarText}>History</Text>
            </Pressable>
          ) : null}
        </View>
        {sending ? (
          <Pressable onPress={() => abortRef.current?.abort()} style={styles.toolbarBtn}>
            <Text style={[styles.toolbarText, styles.cancelText]}>Cancel</Text>
          </Pressable>
        ) : null}
      </View>

      <FlatList
        ref={listRef}
        data={messages}
        keyExtractor={(item) => item.id}
        renderItem={({ item }) => (
          <View>
            <MessageBubble message={item}>
              {item.role === 'assistant' ? <MarkdownReply text={item.text} /> : null}
            </MessageBubble>
            {item.truncated ? (
              <View style={styles.truncatedRow}>
                <Text style={styles.truncatedText}>Cut off at the reply length limit</Text>
                {item.id === last?.id && !sending && !loading ? (
                  <Pressable
                    accessibilityRole="button"
                    onPress={() => void send(CONTINUE_MESSAGE, 'Continue')}
                    style={({ pressed }) => [styles.continueBtn, pressed && styles.pressed]}
                  >
                    <Text style={styles.continueText}>Continue</Text>
                  </Pressable>
                ) : null}
              </View>
            ) : null}
            {item.fromModel ? <ReplyActions text={item.text} reasoning={item.reasoning} /> : null}
          </View>
        )}
        contentContainerStyle={styles.list}
        onContentSizeChange={() => listRef.current?.scrollToEnd({ animated: true })}
      />

      {loading && messages.length === 0 ? (
        <ThinkingIndicator label="Loading conversation…" />
      ) : null}

      {sending ? (
        <ThinkingIndicator
          label={
            think
              ? 'LAIA is reasoning first… this can take 20 seconds or more'
              : 'LAIA is replying…'
          }
        />
      ) : null}

      <View style={styles.composer}>
        <View style={styles.thinkRow}>
          <Switch
            accessibilityLabel="Think before replying"
            value={think}
            onValueChange={setThink}
            disabled={sending}
            trackColor={{ false: colors.border, true: colors.accentSoft }}
            thumbColor={think ? colors.accent : colors.textMuted}
          />
          <Text style={styles.thinkLabel}>Think</Text>
          <Text style={styles.thinkHint}>
            {think ? 'Better on hard questions; much slower' : 'Off: fast replies'}
          </Text>
        </View>
        <View style={styles.inputRow}>
          <TextInput
            editable={!sending}
            multiline
            placeholder="Message LAIA…"
            placeholderTextColor={colors.textDim}
            style={styles.input}
            value={draft}
            onChangeText={setDraft}
          />
          <Pressable
            accessibilityRole="button"
            disabled={sending || !draft.trim()}
            onPress={() => void send(draft)}
            style={({ pressed }) => [
              styles.send,
              (sending || !draft.trim()) && styles.sendDisabled,
              pressed && styles.pressed,
            ]}
          >
            <Text style={styles.sendText}>Send</Text>
          </Pressable>
        </View>
      </View>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  flex: { flex: 1, backgroundColor: colors.bg },
  center: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    padding: 24,
    backgroundColor: colors.bg,
  },
  missing: {
    color: colors.textMuted,
    fontFamily: 'DMSans_400Regular',
    fontSize: 16,
    textAlign: 'center',
  },
  toolbar: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    paddingHorizontal: 16,
    paddingVertical: 8,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  toolbarGroup: {
    flexDirection: 'row',
    gap: 16,
  },
  toolbarBtn: {
    paddingVertical: 6,
    paddingHorizontal: 4,
  },
  toolbarText: {
    color: colors.accent,
    fontFamily: 'DMSans_500Medium',
    fontSize: 14,
  },
  cancelText: {
    color: colors.warning,
  },
  list: {
    paddingVertical: 16,
    flexGrow: 1,
  },
  truncatedRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    marginTop: -4,
    marginBottom: 8,
    paddingHorizontal: 20,
  },
  truncatedText: {
    color: colors.warning,
    fontFamily: 'DMSans_500Medium',
    fontSize: 12,
  },
  continueBtn: {
    borderWidth: 1,
    borderColor: colors.accent,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 6,
  },
  continueText: {
    color: colors.accent,
    fontFamily: 'DMSans_600SemiBold',
    fontSize: 13,
  },
  composer: {
    gap: 8,
    paddingHorizontal: 12,
    paddingTop: 8,
    paddingBottom: 12,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.border,
    backgroundColor: colors.bgElevated,
  },
  thinkRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  thinkLabel: {
    color: colors.text,
    fontFamily: 'DMSans_600SemiBold',
    fontSize: 14,
  },
  thinkHint: {
    flex: 1,
    color: colors.textDim,
    fontFamily: 'DMSans_400Regular',
    fontSize: 12,
  },
  inputRow: {
    flexDirection: 'row',
    alignItems: 'flex-end',
    gap: 10,
  },
  input: {
    flex: 1,
    maxHeight: 120,
    minHeight: 44,
    backgroundColor: colors.bgInput,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: 12,
    color: colors.text,
    fontFamily: 'DMSans_400Regular',
    fontSize: 16,
  },
  send: {
    backgroundColor: colors.accent,
    borderRadius: 12,
    paddingHorizontal: 16,
    paddingVertical: 12,
  },
  sendDisabled: {
    opacity: 0.4,
  },
  sendText: {
    color: colors.accentText,
    fontFamily: 'DMSans_600SemiBold',
    fontSize: 15,
  },
  pressed: {
    opacity: 0.85,
  },
});
