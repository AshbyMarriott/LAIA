/** Morning summary preferences. They live on the phone, not the server. */

import * as SecureStore from 'expo-secure-store';
import { Platform } from 'react-native';

export interface SummaryPreferences {
  enabled: boolean;
  /** Local time, "HH:MM", 24-hour. */
  time: string;
}

export const DEFAULT_SUMMARY: SummaryPreferences = { enabled: true, time: '08:00' };

const KEY = 'laia.morningSummary';

async function read(): Promise<string | null> {
  if (Platform.OS === 'web') {
    return globalThis.localStorage?.getItem(KEY) ?? null;
  }
  return SecureStore.getItemAsync(KEY);
}

async function write(value: string): Promise<void> {
  if (Platform.OS === 'web') {
    globalThis.localStorage?.setItem(KEY, value);
    return;
  }
  await SecureStore.setItemAsync(KEY, value);
}

const TIME = /^([01]\d|2[0-3]):[0-5]\d$/;

export async function loadSummaryPreferences(): Promise<SummaryPreferences> {
  try {
    const raw = await read();
    if (!raw) {
      return DEFAULT_SUMMARY;
    }
    const parsed = JSON.parse(raw) as Partial<SummaryPreferences>;
    return {
      enabled: typeof parsed.enabled === 'boolean' ? parsed.enabled : DEFAULT_SUMMARY.enabled,
      time:
        typeof parsed.time === 'string' && TIME.test(parsed.time)
          ? parsed.time
          : DEFAULT_SUMMARY.time,
    };
  } catch {
    return DEFAULT_SUMMARY;
  }
}

export async function saveSummaryPreferences(prefs: SummaryPreferences): Promise<void> {
  await write(JSON.stringify(prefs));
}

export function timeToDate(time: string): Date {
  const [hour, minute] = time.split(':').map(Number);
  const date = new Date();
  date.setHours(hour, minute, 0, 0);
  return date;
}

export function dateToTime(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function formatTime(time: string): string {
  return timeToDate(time).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}
