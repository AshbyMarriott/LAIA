/**
 * Reminder choices on the event screen, and their wording. The wording mirrors
 * describe_reminder in src/laia/services/reminders.py so the app and the Assistant agree.
 *
 * Timed events: minutes before the start. All-day events: minutes before the event's
 * midnight start, so the reminder is a clock time on the day before (720 = 12:00 PM).
 */

export interface ReminderOption {
  value: number | null;
  label: string;
}

const TIMED_VALUES: (number | null)[] = [null, 0, 5, 10, 15, 30, 60, 120, 1440];
const ALL_DAY_VALUES: (number | null)[] = [null, 900, 720, 360, 240];

function plural(count: number, unit: string): string {
  return `${count} ${unit}${count === 1 ? '' : 's'}`;
}

function clockLabel(minutesAfterMidnight: number): string {
  const date = new Date(2000, 0, 1, Math.floor(minutesAfterMidnight / 60), minutesAfterMidnight % 60);
  return date.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

export function describeReminder(minutes: number | null, allDay: boolean): string {
  if (minutes == null) {
    return 'Off';
  }
  if (allDay) {
    return `${clockLabel(1440 - minutes)} the day before`;
  }
  if (minutes === 0) {
    return 'At the start';
  }
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  const mins = minutes % 60;
  const parts: string[] = [];
  if (days) parts.push(plural(days, 'day'));
  if (hours) parts.push(plural(hours, 'hour'));
  if (mins) parts.push(plural(mins, 'minute'));
  return `${parts.join(' ')} before`;
}

/** The preset choices for an event, plus its current setting if that isn't a preset. */
export function reminderOptions(current: number | null, allDay: boolean): ReminderOption[] {
  const values = [...(allDay ? ALL_DAY_VALUES : TIMED_VALUES)];
  if (!values.includes(current)) {
    values.push(current);
    values.sort((a, b) => (a ?? -1) - (b ?? -1));
  }
  return values.map((value) => ({ value, label: describeReminder(value, allDay) }));
}
