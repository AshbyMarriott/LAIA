/** Settings section: the morning summary switch and time, and the notification status. */

import DateTimePicker, { DateTimePickerAndroid } from '@react-native-community/datetimepicker';
import { Platform, Pressable, StyleSheet, Switch, Text, View } from 'react-native';

import { colors } from '@/src/theme/colors';

import { dateToTime, formatTime, timeToDate } from './preferences';
import { useReminderSync } from './ReminderSyncContext';

export function SummarySettings() {
  const { summary, setSummary, status, sync } = useReminderSync();

  function changeTime(date: Date) {
    const time = dateToTime(date);
    if (time !== summary.time) {
      void setSummary({ ...summary, time });
    }
  }

  function openAndroidPicker() {
    DateTimePickerAndroid.open({
      value: timeToDate(summary.time),
      mode: 'time',
      display: 'spinner',
      onValueChange: (_event, date) => changeTime(date),
    });
  }

  return (
    <View>
      <Text style={styles.section}>Notifications</Text>
      <Text style={styles.help}>
        Event reminders are set on each event. The morning summary says how many events you have
        that day and when the first one starts. Days with no events get no summary.
      </Text>

      <View style={styles.row}>
        <Text style={styles.rowLabel}>Morning summary</Text>
        <Switch
          value={summary.enabled}
          onValueChange={(enabled) => void setSummary({ ...summary, enabled })}
          trackColor={{ true: colors.accent, false: colors.border }}
        />
      </View>

      {summary.enabled ? (
        Platform.OS === 'ios' ? (
          <DateTimePicker
            value={timeToDate(summary.time)}
            mode="time"
            display="spinner"
            minuteInterval={5}
            themeVariant="dark"
            textColor={colors.text}
            onValueChange={(_event, date) => changeTime(date)}
          />
        ) : Platform.OS === 'android' ? (
          <Pressable
            onPress={openAndroidPicker}
            style={({ pressed }) => [styles.row, pressed && styles.pressed]}
          >
            <Text style={styles.rowLabel}>Time</Text>
            <Text style={styles.value}>{formatTime(summary.time)}</Text>
          </Pressable>
        ) : null
      ) : null}

      {Platform.OS === 'web' ? (
        <Text style={styles.status}>Notifications need the phone app.</Text>
      ) : status.permission === 'denied' ? (
        <Text style={styles.warning}>
          Notifications are off for LAIA. Turn them on in the phone's Settings app.
        </Text>
      ) : status.scheduled != null ? (
        <Text style={styles.status}>
          {status.scheduled} notification{status.scheduled === 1 ? '' : 's'} scheduled
          {status.lastSyncedAt
            ? `, updated ${status.lastSyncedAt.toLocaleTimeString(undefined, {
                hour: 'numeric',
                minute: '2-digit',
              })}`
            : ''}
          .
        </Text>
      ) : null}
      {status.error ? <Text style={styles.error}>Couldn't update: {status.error}</Text> : null}

      {Platform.OS !== 'web' ? (
        <Pressable onPress={() => void sync()} style={styles.linkBtn}>
          <Text style={styles.linkText}>Update notifications now</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  section: {
    marginTop: 36,
    color: colors.text,
    fontFamily: 'SourceSerif4_600SemiBold',
    fontSize: 22,
    marginBottom: 6,
  },
  help: {
    color: colors.textMuted,
    fontFamily: 'DMSans_400Regular',
    fontSize: 14,
    lineHeight: 20,
    marginBottom: 12,
  },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingVertical: 10,
  },
  rowLabel: {
    color: colors.text,
    fontFamily: 'DMSans_500Medium',
    fontSize: 16,
  },
  value: {
    color: colors.accent,
    fontFamily: 'DMSans_600SemiBold',
    fontSize: 16,
  },
  status: {
    marginTop: 8,
    color: colors.textMuted,
    fontFamily: 'DMSans_400Regular',
    fontSize: 13,
  },
  warning: {
    marginTop: 8,
    color: colors.warning,
    fontFamily: 'DMSans_500Medium',
    fontSize: 14,
  },
  error: {
    marginTop: 8,
    color: colors.danger,
    fontFamily: 'DMSans_500Medium',
    fontSize: 13,
  },
  linkBtn: { marginTop: 8, paddingVertical: 8 },
  linkText: { color: colors.accent, fontFamily: 'DMSans_500Medium', fontSize: 15 },
  pressed: { opacity: 0.85 },
});
