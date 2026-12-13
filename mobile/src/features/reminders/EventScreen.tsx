/**
 * One event, opened from the Calendar tab or a notification: its details, its reminder, and
 * delete (after a confirmation). Every change resyncs the phone's notifications.
 */

import { router, Stack, useLocalSearchParams } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';

import { describeError, LaiaApiError } from '@/src/api/errors';
import type { EventRead } from '@/src/api/types';
import { formatWhen } from '@/src/components/EventRow';
import { useSettings } from '@/src/context/SettingsContext';
import { colors } from '@/src/theme/colors';

import { reminderOptions } from './reminderOptions';
import { useReminderSync } from './ReminderSyncContext';

function leave() {
  if (router.canGoBack()) {
    router.back();
  } else {
    router.replace('/(tabs)/calendar');
  }
}

export function EventScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const { client } = useSettings();
  const { sync, status } = useReminderSync();
  const [event, setEvent] = useState<EventRead | null>(null);
  const [missing, setMissing] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState<number | null | 'delete' | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!client || !id) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      setEvent(await client.getEvent(id));
      setMissing(false);
    } catch (err) {
      if (err instanceof LaiaApiError && err.status === 404) {
        setMissing(true);
      } else {
        setError(describeError(err));
      }
    } finally {
      setLoading(false);
    }
  }, [client, id]);

  useEffect(() => {
    void load();
  }, [load]);

  async function chooseReminder(value: number | null) {
    if (!client || !event || saving !== undefined || value === event.reminder_minutes_before) {
      return;
    }
    setSaving(value);
    setError(null);
    try {
      setEvent(await client.updateEvent(event.id, { reminder_minutes_before: value }));
      await sync();
    } catch (err) {
      setError(describeError(err));
    } finally {
      setSaving(undefined);
    }
  }

  async function deleteEvent() {
    if (!client || !event) {
      return;
    }
    setSaving('delete');
    setError(null);
    try {
      await client.deleteEvent(event.id);
      await sync();
      leave();
    } catch (err) {
      setError(describeError(err));
      setSaving(undefined);
    }
  }

  function confirmDelete() {
    if (!event) {
      return;
    }
    Alert.alert('Delete this event?', `"${event.title}" will be removed from your calendar.`, [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Delete', style: 'destructive', onPress: () => void deleteEvent() },
    ]);
  }

  if (!client) {
    return (
      <View style={styles.center}>
        <Text style={styles.muted}>Configure the host URL and API key in Settings.</Text>
      </View>
    );
  }

  if (loading && !event) {
    return (
      <View style={styles.center}>
        <ActivityIndicator color={colors.accent} />
      </View>
    );
  }

  if (missing) {
    return (
      <View style={styles.center}>
        <Text style={styles.muted}>This event no longer exists.</Text>
      </View>
    );
  }

  if (!event) {
    return (
      <View style={styles.center}>
        <Text style={styles.error}>{error ?? 'Could not load this event.'}</Text>
        <Pressable onPress={() => void load()} style={styles.retry}>
          <Text style={styles.retryText}>Try again</Text>
        </Pressable>
      </View>
    );
  }

  const busy = saving !== undefined;

  return (
    <ScrollView contentContainerStyle={styles.container}>
      <Stack.Screen options={{ title: event.all_day ? 'All-day event' : 'Event' }} />
      <Text style={styles.title}>{event.title}</Text>
      <Text style={styles.when}>{formatWhen(event)}</Text>
      {event.location ? <Text style={styles.detail}>{event.location}</Text> : null}
      {event.description ? <Text style={styles.detail}>{event.description}</Text> : null}

      <Text style={styles.section}>Reminder</Text>
      {event.all_day ? (
        <Text style={styles.help}>All-day reminders go off the day before.</Text>
      ) : null}
      {status.permission === 'denied' ? (
        <Text style={styles.warning}>
          Notifications are off for LAIA. Turn them on in the phone's Settings app.
        </Text>
      ) : null}
      <View style={styles.options}>
        {reminderOptions(event.reminder_minutes_before, event.all_day).map((option) => {
          const selected = option.value === event.reminder_minutes_before;
          return (
            <Pressable
              key={String(option.value)}
              accessibilityRole="radio"
              accessibilityState={{ selected, disabled: busy }}
              disabled={busy}
              onPress={() => void chooseReminder(option.value)}
              style={({ pressed }) => [styles.option, pressed && styles.pressed]}
            >
              <Text style={[styles.optionText, selected && styles.optionSelected]}>
                {option.label}
              </Text>
              {saving === option.value ? (
                <ActivityIndicator color={colors.accent} size="small" />
              ) : selected ? (
                <Text style={styles.check}>✓</Text>
              ) : null}
            </Pressable>
          );
        })}
      </View>

      {error ? <Text style={styles.error}>{error}</Text> : null}

      <Pressable
        accessibilityRole="button"
        disabled={busy}
        onPress={confirmDelete}
        style={({ pressed }) => [styles.deleteBtn, busy && styles.disabled, pressed && styles.pressed]}
      >
        {saving === 'delete' ? (
          <ActivityIndicator color={colors.danger} />
        ) : (
          <Text style={styles.deleteText}>Delete event</Text>
        )}
      </Pressable>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container: {
    padding: 20,
    paddingBottom: 48,
    backgroundColor: colors.bg,
    flexGrow: 1,
  },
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
    fontSize: 16,
    textAlign: 'center',
  },
  title: {
    color: colors.text,
    fontFamily: 'SourceSerif4_600SemiBold',
    fontSize: 24,
  },
  when: {
    marginTop: 6,
    color: colors.accent,
    fontFamily: 'DMSans_500Medium',
    fontSize: 15,
  },
  detail: {
    marginTop: 8,
    color: colors.textMuted,
    fontFamily: 'DMSans_400Regular',
    fontSize: 15,
    lineHeight: 21,
  },
  section: {
    marginTop: 28,
    marginBottom: 6,
    color: colors.text,
    fontFamily: 'DMSans_600SemiBold',
    fontSize: 12,
    letterSpacing: 0.4,
    textTransform: 'uppercase',
  },
  help: {
    marginBottom: 8,
    color: colors.textMuted,
    fontFamily: 'DMSans_400Regular',
    fontSize: 14,
  },
  warning: {
    marginBottom: 8,
    color: colors.warning,
    fontFamily: 'DMSans_500Medium',
    fontSize: 14,
  },
  options: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 12,
    overflow: 'hidden',
  },
  option: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 14,
    paddingVertical: 13,
    backgroundColor: colors.bgInput,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  optionText: {
    color: colors.text,
    fontFamily: 'DMSans_400Regular',
    fontSize: 16,
  },
  optionSelected: {
    color: colors.accent,
    fontFamily: 'DMSans_600SemiBold',
  },
  check: {
    color: colors.accent,
    fontSize: 16,
  },
  error: {
    marginTop: 12,
    color: colors.danger,
    fontFamily: 'DMSans_500Medium',
    fontSize: 14,
    textAlign: 'center',
  },
  retry: { marginTop: 12, padding: 8 },
  retryText: { color: colors.accent, fontFamily: 'DMSans_500Medium', fontSize: 15 },
  deleteBtn: {
    marginTop: 32,
    alignItems: 'center',
    paddingVertical: 14,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.danger,
  },
  deleteText: {
    color: colors.danger,
    fontFamily: 'DMSans_600SemiBold',
    fontSize: 16,
  },
  disabled: { opacity: 0.45 },
  pressed: { opacity: 0.85 },
});
