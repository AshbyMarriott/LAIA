/**
 * Keeps the phone's scheduled notifications in step with the server.
 *
 * A sync fetches the server's schedule and replaces everything scheduled. It runs when the app
 * opens or returns to the foreground, when credentials change, when the summary settings
 * change, and when a screen calls sync() after changing an event. Changes made elsewhere (REST,
 * Postman, the CLI) reach the phone at its next sync.
 */

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { AppState, Platform } from 'react-native';

import { describeError } from '@/src/api/errors';
import { useSettings } from '@/src/context/SettingsContext';

import { fetchSchedule } from './api';
import {
  cancelAll,
  configureNotifications,
  ensurePermission,
  replaceScheduled,
  type PermissionState,
} from './notifications';
import {
  DEFAULT_SUMMARY,
  loadSummaryPreferences,
  saveSummaryPreferences,
  type SummaryPreferences,
} from './preferences';

export interface SyncStatus {
  permission: PermissionState | null;
  /** Notifications pending on the phone after the last successful sync. */
  scheduled: number | null;
  lastSyncedAt: Date | null;
  error: string | null;
}

interface ReminderSyncValue {
  sync: () => Promise<void>;
  summary: SummaryPreferences;
  setSummary: (next: SummaryPreferences) => Promise<void>;
  status: SyncStatus;
}

const ReminderSyncContext = createContext<ReminderSyncValue | null>(null);

function phoneTimezone(): string | null {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone ?? null;
  } catch {
    return null;
  }
}

export function ReminderSyncProvider({ children }: { children: React.ReactNode }) {
  const { client } = useSettings();
  const [summary, setSummaryState] = useState<SummaryPreferences>(DEFAULT_SUMMARY);
  const [summaryLoaded, setSummaryLoaded] = useState(false);
  const [status, setStatus] = useState<SyncStatus>({
    permission: null,
    scheduled: null,
    lastSyncedAt: null,
    error: null,
  });

  // Refs so a sync started right after a change sees the new values.
  const clientRef = useRef(client);
  clientRef.current = client;
  const summaryRef = useRef(summary);
  summaryRef.current = summary;

  const runOnce = useCallback(async () => {
    const current = clientRef.current;
    if (!current || Platform.OS === 'web') {
      return;
    }
    try {
      const permission = await ensurePermission();
      if (permission !== 'granted') {
        setStatus((prev) => ({ ...prev, permission, scheduled: 0, error: null }));
        return;
      }
      const timezone = phoneTimezone();
      if (!timezone) {
        setStatus((prev) => ({ ...prev, permission, error: "Couldn't read the phone's timezone." }));
        return;
      }
      const prefs = summaryRef.current;
      const schedule = await fetchSchedule(current, {
        timezone,
        summaryTime: prefs.enabled ? prefs.time : null,
      });
      const scheduled = await replaceScheduled(schedule.items);
      setStatus({ permission, scheduled, lastSyncedAt: new Date(), error: null });
    } catch (err) {
      // Keep what is already scheduled: the phone may just be off the VPN.
      setStatus((prev) => ({ ...prev, error: describeError(err) }));
    }
  }, []);

  // One sync at a time. A request during a sync runs once more afterwards, so the last
  // change always wins.
  const running = useRef<Promise<void> | null>(null);
  const again = useRef(false);
  const sync = useCallback((): Promise<void> => {
    if (running.current) {
      again.current = true;
      return running.current;
    }
    const loop = async () => {
      do {
        again.current = false;
        await runOnce();
      } while (again.current);
    };
    running.current = loop().finally(() => {
      running.current = null;
    });
    return running.current;
  }, [runOnce]);

  const setSummary = useCallback(
    async (next: SummaryPreferences) => {
      summaryRef.current = next;
      setSummaryState(next);
      await saveSummaryPreferences(next);
      // Scheduled summaries keep their old time and text until replaced.
      await sync();
    },
    [sync],
  );

  useEffect(() => {
    configureNotifications();
    void loadSummaryPreferences().then((prefs) => {
      summaryRef.current = prefs;
      setSummaryState(prefs);
      setSummaryLoaded(true);
    });
  }, []);

  useEffect(() => {
    if (!summaryLoaded) {
      return;
    }
    if (client) {
      void sync();
    } else {
      // Credentials cleared: stop reminding about a calendar the app can no longer reach.
      void cancelAll();
      setStatus({ permission: null, scheduled: null, lastSyncedAt: null, error: null });
    }
  }, [client, summaryLoaded, sync]);

  useEffect(() => {
    const subscription = AppState.addEventListener('change', (state) => {
      if (state === 'active' && summaryLoaded) {
        void sync();
      }
    });
    return () => subscription.remove();
  }, [summaryLoaded, sync]);

  const value = useMemo(
    () => ({ sync, summary, setSummary, status }),
    [sync, summary, setSummary, status],
  );

  return <ReminderSyncContext.Provider value={value}>{children}</ReminderSyncContext.Provider>;
}

export function useReminderSync(): ReminderSyncValue {
  const ctx = useContext(ReminderSyncContext);
  if (!ctx) {
    throw new Error('useReminderSync must be used within ReminderSyncProvider');
  }
  return ctx;
}
