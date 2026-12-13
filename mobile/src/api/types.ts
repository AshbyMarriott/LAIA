/** Types mirrored from LAIA FastAPI schemas (src/laia/schemas/). */

export type PendingType = 'disambiguation' | 'confirmation' | 'slot_clarification';

export interface PendingDisambiguationOption {
  id: string;
  label: string;
}

export interface PendingState {
  type: PendingType;
  command?: string | null;
  options?: PendingDisambiguationOption[] | null;
  target_event_id?: string | null;
  clarification_question?: string | null;
}

export interface ActionResult {
  command: string;
  result: Record<string, unknown>;
}

export interface ChatRequest {
  conversation_id?: string | null;
  message: string;
}

export interface ChatResponse {
  conversation_id: string;
  reply: string;
  action: ActionResult | null;
  pending: PendingState | null;
}

export interface EventRead {
  id: string;
  title: string;
  description: string | null;
  location: string | null;
  start_at: string;
  end_at: string;
  timezone: string;
  all_day: boolean;
  /**
   * Null when the reminder is off. Timed events: minutes before the start. All-day events:
   * minutes before the event's midnight start, so 720 is 12:00 PM the day before.
   */
  reminder_minutes_before: number | null;
  /** When the reminder fires, worked out by the server; null when it is off. */
  reminder_at: string | null;
  created_at: string;
  updated_at: string;
}

/** PATCH /api/events/{id}. Leave a field out to keep it; reminder null turns it off. */
export interface EventUpdate {
  title?: string;
  description?: string | null;
  location?: string | null;
  start_at?: string;
  end_at?: string;
  timezone?: string;
  all_day?: boolean;
  reminder_minutes_before?: number | null;
}

export interface EventList {
  items: EventRead[];
  total: number;
}

export interface OllamaHealth {
  ok?: boolean;
  status?: string;
  model?: string;
  [key: string]: unknown;
}

export interface ConnectionCheckResult {
  apiOk: boolean;
  ollamaOk: boolean;
  ollama?: OllamaHealth;
  error?: string;
}
