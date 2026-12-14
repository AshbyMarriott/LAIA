/**
 * Past chats, newest first. Shows the list saved on the phone at once, then refreshes it
 * from the server. Tapping a chat opens it in the Chat tab; deleting one removes it from the
 * server and the phone.
 */

import { router, useFocusEffect } from 'expo-router';
import { useCallback, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  FlatList,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  View,
} from 'react-native';

import { describeError } from '@/src/api/errors';
import { useSettings } from '@/src/context/SettingsContext';
import { colors } from '@/src/theme/colors';

import { type ConversationSummary, deleteConversation, listConversations } from './api';
import { forgetConversation, loadSavedChats, saveConversationList } from './cache';

const PAGE_SIZE = 50;

function formatWhen(iso: string): string {
  const when = new Date(iso);
  const now = new Date();
  if (when.toDateString() === now.toDateString()) {
    return when.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  }
  const sameYear = when.getFullYear() === now.getFullYear();
  return when.toLocaleDateString([], {
    month: 'short',
    day: 'numeric',
    ...(sameYear ? {} : { year: 'numeric' }),
  });
}

export function HistoryScreen() {
  const { client, settings } = useSettings();
  const server = settings?.baseUrl ?? '';
  const [items, setItems] = useState<ConversationSummary[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const loadSeq = useRef(0);

  const refresh = useCallback(async () => {
    if (!client) {
      return;
    }
    const seq = ++loadSeq.current;
    setRefreshing(true);
    try {
      const page = await listConversations(client, { limit: PAGE_SIZE });
      if (seq !== loadSeq.current) {
        return;
      }
      setItems(page.conversations);
      setNextCursor(page.next_cursor);
      setNotice(null);
      void saveConversationList(server, page.conversations);
    } catch (err) {
      if (seq === loadSeq.current) {
        setNotice(`Showing chats saved on this phone. ${describeError(err)}`);
      }
    } finally {
      if (seq === loadSeq.current) {
        setRefreshing(false);
        setLoaded(true);
      }
    }
  }, [client, server]);

  useFocusEffect(
    useCallback(() => {
      let active = true;
      void (async () => {
        const saved = await loadSavedChats(server);
        if (active && loadSeq.current === 0) {
          setItems(saved.conversations);
        }
        if (active) {
          await refresh();
        }
      })();
      return () => {
        active = false;
      };
    }, [refresh, server]),
  );

  async function loadMore() {
    if (!client || !nextCursor || loadingMore) {
      return;
    }
    setLoadingMore(true);
    const seq = loadSeq.current;
    try {
      const page = await listConversations(client, { limit: PAGE_SIZE, cursor: nextCursor });
      if (seq !== loadSeq.current) {
        return;
      }
      setItems((prev) => [
        ...prev,
        ...page.conversations.filter((c) => !prev.some((p) => p.id === c.id)),
      ]);
      setNextCursor(page.next_cursor);
    } catch (err) {
      setNotice(describeError(err));
    } finally {
      setLoadingMore(false);
    }
  }

  function open(item: ConversationSummary) {
    router.navigate({ pathname: '/chat', params: { open: item.id } });
  }

  function confirmDelete(item: ConversationSummary) {
    Alert.alert(
      'Delete this chat?',
      `"${item.title ?? 'Untitled chat'}" will be deleted from LAIA and this phone.`,
      [
        { text: 'Cancel', style: 'cancel' },
        { text: 'Delete', style: 'destructive', onPress: () => void remove(item) },
      ],
    );
  }

  async function remove(item: ConversationSummary) {
    if (!client) {
      return;
    }
    try {
      await deleteConversation(client, item.id);
    } catch (err) {
      Alert.alert("Couldn't delete the chat", describeError(err));
      return;
    }
    void forgetConversation(server, item.id);
    setItems((prev) => prev.filter((c) => c.id !== item.id));
  }

  if (!client) {
    return (
      <View style={styles.center}>
        <Text style={styles.muted}>Configure the host URL and API key in Settings.</Text>
      </View>
    );
  }

  return (
    <FlatList
      style={styles.flex}
      data={items}
      keyExtractor={(item) => item.id}
      refreshControl={
        <RefreshControl
          refreshing={refreshing}
          onRefresh={() => void refresh()}
          tintColor={colors.textMuted}
        />
      }
      ListHeaderComponent={notice ? <Text style={styles.notice}>{notice}</Text> : undefined}
      ListEmptyComponent={
        loaded ? (
          <Text style={[styles.muted, styles.empty]}>No chats yet.</Text>
        ) : (
          <ActivityIndicator style={styles.empty} color={colors.textMuted} />
        )
      }
      ListFooterComponent={
        nextCursor ? (
          <Pressable
            accessibilityRole="button"
            onPress={() => void loadMore()}
            disabled={loadingMore}
            style={({ pressed }) => [styles.more, pressed && styles.pressed]}
          >
            <Text style={styles.moreText}>{loadingMore ? 'Loading…' : 'Older chats'}</Text>
          </Pressable>
        ) : undefined
      }
      renderItem={({ item }) => (
        <View style={styles.row}>
          <Pressable
            accessibilityRole="button"
            onPress={() => open(item)}
            onLongPress={() => confirmDelete(item)}
            style={({ pressed }) => [styles.rowMain, pressed && styles.pressed]}
          >
            <Text style={styles.title} numberOfLines={2}>
              {item.title ?? 'Untitled chat'}
            </Text>
            <Text style={styles.when}>{formatWhen(item.updated_at)}</Text>
          </Pressable>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={`Delete ${item.title ?? 'chat'}`}
            onPress={() => confirmDelete(item)}
            hitSlop={8}
            style={({ pressed }) => [styles.delete, pressed && styles.pressed]}
          >
            <Text style={styles.deleteText}>Delete</Text>
          </Pressable>
        </View>
      )}
    />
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
  muted: {
    color: colors.textMuted,
    fontFamily: 'DMSans_400Regular',
    fontSize: 15,
    textAlign: 'center',
  },
  empty: {
    marginTop: 48,
  },
  notice: {
    color: colors.warning,
    fontFamily: 'DMSans_400Regular',
    fontSize: 13,
    paddingHorizontal: 16,
    paddingVertical: 10,
  },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  rowMain: {
    flex: 1,
    paddingHorizontal: 16,
    paddingVertical: 14,
    gap: 4,
  },
  title: {
    color: colors.text,
    fontFamily: 'DMSans_500Medium',
    fontSize: 16,
  },
  when: {
    color: colors.textDim,
    fontFamily: 'DMSans_400Regular',
    fontSize: 12,
  },
  delete: {
    paddingHorizontal: 16,
    paddingVertical: 14,
  },
  deleteText: {
    color: colors.danger,
    fontFamily: 'DMSans_500Medium',
    fontSize: 13,
  },
  more: {
    alignItems: 'center',
    paddingVertical: 16,
  },
  moreText: {
    color: colors.accent,
    fontFamily: 'DMSans_500Medium',
    fontSize: 14,
  },
  pressed: {
    opacity: 0.6,
  },
});
