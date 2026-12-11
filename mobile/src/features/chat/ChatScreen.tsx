/**
 * General chat with the local model. Separate from the calendar Assistant tab: it never
 * changes events, and the two screens share only the client, theme and bubble components.
 *
 * The conversation lives in screen state only. The server keeps the model's memory of it
 * (until restart or 12 idle hours); "New chat" starts a fresh conversation_id.
 */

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

import { describeError } from '@/src/api/errors';
import { MessageBubble, type ChatMessage } from '@/src/components/MessageBubble';
import { ThinkingIndicator } from '@/src/components/PendingActions';
import { useSettings } from '@/src/context/SettingsContext';
import { colors } from '@/src/theme/colors';

import { sendGeneralChat } from './api';
import { MarkdownReply } from './MarkdownReply';

interface Message extends ChatMessage {
  truncated?: boolean;
}

const WELCOME =
  "Ask me anything. I run on your own machine, and this chat doesn't touch your calendar.";
// What "Continue" sends. The cut-off reply is in the server's history, so the model sees it.
const CONTINUE_MESSAGE = 'Continue from exactly where you stopped.';

let messageSeq = 0;
function nextId(prefix: string): string {
  messageSeq += 1;
  return `${prefix}-${Date.now()}-${messageSeq}`;
}

function welcome(): Message[] {
  return [{ id: nextId('assistant'), role: 'assistant', text: WELCOME }];
}

export function ChatScreen() {
  const { client } = useSettings();
  const [messages, setMessages] = useState<Message[]>(welcome);
  const [draft, setDraft] = useState('');
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [think, setThink] = useState(false);
  const [sending, setSending] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const listRef = useRef<FlatList<Message>>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const send = useCallback(
    async (text: string, shown: string = text) => {
      const trimmed = text.trim();
      if (!trimmed || !client || sending) {
        return;
      }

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
        setConversationId(response.conversation_id);
        setMessages((prev) => [
          ...prev,
          {
            id: nextId('assistant'),
            role: 'assistant',
            text: response.reply,
            truncated: response.truncated,
          },
        ]);
      } catch (err) {
        const cancelled = err instanceof Error && err.name === 'AbortError';
        setMessages((prev) => [
          ...prev,
          {
            id: nextId('system'),
            role: 'system',
            // The server doesn't stop when the phone gives up, so it may still finish the
            // reply and keep it in the model's memory of this conversation.
            text: cancelled
              ? 'Cancelled. The server may still finish that reply and remember it.'
              : describeError(err),
          },
        ]);
      } finally {
        setSending(false);
        abortRef.current = null;
      }
    },
    [client, conversationId, sending, think],
  );

  function onNewChat() {
    abortRef.current?.abort();
    setConversationId(null);
    setSending(false);
    setMessages(welcome());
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
        <Pressable onPress={onNewChat} style={styles.toolbarBtn}>
          <Text style={styles.toolbarText}>New chat</Text>
        </Pressable>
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
                {item.id === last?.id && !sending ? (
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
          </View>
        )}
        contentContainerStyle={styles.list}
        onContentSizeChange={() => listRef.current?.scrollToEnd({ animated: true })}
      />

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
    marginBottom: 12,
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
