/**
 * Open the event a tapped notification is about. A summary opens the day's first event.
 *
 * Mount this only where the app is ready to navigate (the tabs layout), so a tap that starts
 * the app is handled after the start screen has redirected, not raced by it.
 */

import * as Notifications from 'expo-notifications';
import { router } from 'expo-router';
import { useEffect } from 'react';
import { Platform } from 'react-native';

import { eventIdFromResponse } from './notifications';

export function useNotificationTaps(): void {
  const response = Notifications.useLastNotificationResponse();

  useEffect(() => {
    if (Platform.OS === 'web' || !response) {
      return;
    }
    if (response.actionIdentifier !== Notifications.DEFAULT_ACTION_IDENTIFIER) {
      return;
    }
    const eventId = eventIdFromResponse(response);
    // Clear it so remounting the tabs doesn't open the same event again.
    Notifications.clearLastNotificationResponse();
    if (eventId) {
      router.push({ pathname: '/event/[id]', params: { id: eventId } });
    }
  }, [response]);
}
