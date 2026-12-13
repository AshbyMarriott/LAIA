/**
 * Notification schedule API (GET /api/notifications/schedule). Types mirror
 * src/laia/notifications/schemas.py on the server; they are hand-written, so update them when
 * that file changes.
 */

import type { LaiaClient } from '@/src/api/client';

export interface ScheduledNotification {
  /** "reminder:<event id>" or "summary:<YYYY-MM-DD>". */
  id: string;
  kind: 'reminder' | 'summary';
  fire_at: string;
  title: string;
  body: string;
  /** The event a tap opens: the reminder's event, or the summary's first event. */
  event_id: string;
}

export interface NotificationSchedule {
  items: ScheduledNotification[];
  generated_at: string;
}

/** iOS keeps at most 64 pending notifications per app; leave a little room. */
export const SCHEDULE_LIMIT = 60;

export function fetchSchedule(
  client: LaiaClient,
  params: { timezone: string; summaryTime: string | null },
  signal?: AbortSignal,
): Promise<NotificationSchedule> {
  const query = new URLSearchParams({ tz: params.timezone, limit: String(SCHEDULE_LIMIT) });
  if (params.summaryTime) {
    query.set('summary_time', params.summaryTime);
  }
  return client.get<NotificationSchedule>(`/api/notifications/schedule?${query}`, signal);
}
