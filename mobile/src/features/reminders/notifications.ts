/**
 * Local notifications on the phone. The server decides what to schedule; this replaces what
 * was scheduled with the server's list. There is no push service.
 */

import * as Notifications from 'expo-notifications';
import { Platform } from 'react-native';

import type { ScheduledNotification } from './api';

const ANDROID_CHANNEL = 'reminders';

export type PermissionState = 'granted' | 'denied' | 'undetermined' | 'unsupported';

/** Data attached to each notification, read back when it is tapped. */
export interface NotificationData {
  eventId: string;
  kind: ScheduledNotification['kind'];
}

let configured = false;

/** Show notifications that arrive while the app is open, too. Safe to call more than once. */
export function configureNotifications(): void {
  if (configured || Platform.OS === 'web') {
    return;
  }
  configured = true;
  Notifications.setNotificationHandler({
    handleNotification: async () => ({
      shouldShowBanner: true,
      shouldShowList: true,
      shouldPlaySound: true,
      shouldSetBadge: false,
    }),
  });
}

/** Ask once; afterwards report what the user chose (they change it in system settings). */
export async function ensurePermission(): Promise<PermissionState> {
  if (Platform.OS === 'web') {
    return 'unsupported';
  }
  if (Platform.OS === 'android') {
    // Android 13+ only shows the permission prompt once a channel exists.
    await Notifications.setNotificationChannelAsync(ANDROID_CHANNEL, {
      name: 'Reminders and summaries',
      importance: Notifications.AndroidImportance.HIGH,
    });
  }
  const current = await Notifications.getPermissionsAsync();
  if (current.granted || current.status === 'denied') {
    return current.granted ? 'granted' : 'denied';
  }
  const asked = await Notifications.requestPermissionsAsync();
  return asked.granted ? 'granted' : asked.status === 'denied' ? 'denied' : 'undetermined';
}

/**
 * Replace every scheduled notification with `items`. A notification's text is fixed when it
 * is scheduled, so each sync starts again from the server's list. Returns how many are pending.
 */
export async function replaceScheduled(items: ScheduledNotification[]): Promise<number> {
  await Notifications.cancelAllScheduledNotificationsAsync();
  const now = Date.now();
  for (const item of items) {
    const date = new Date(item.fire_at);
    if (date.getTime() <= now) {
      continue;
    }
    const data: NotificationData = { eventId: item.event_id, kind: item.kind };
    await Notifications.scheduleNotificationAsync({
      identifier: item.id,
      content: { title: item.title, body: item.body, data: { ...data } },
      trigger: {
        type: Notifications.SchedulableTriggerInputTypes.DATE,
        date,
        channelId: ANDROID_CHANNEL,
      },
    });
  }
  const pending = await Notifications.getAllScheduledNotificationsAsync();
  return pending.length;
}

export async function cancelAll(): Promise<void> {
  if (Platform.OS !== 'web') {
    await Notifications.cancelAllScheduledNotificationsAsync();
  }
}

export function eventIdFromResponse(
  response: Notifications.NotificationResponse | null | undefined,
): string | null {
  const data = response?.notification.request.content.data as Partial<NotificationData> | undefined;
  return typeof data?.eventId === 'string' ? data.eventId : null;
}
