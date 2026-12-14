# LAIA

Self-hosted calendar assistant: a FastAPI service turns natural language into calendar actions using a local Ollama model, stores events in Postgres, and serves a thin Expo mobile client. A separate general chat feature (`/api/chat`) talks to the same local model. Single user, single API key, no external calendar sync.

Usage and setup are in `README.md` and `mobile/README.md`. This file covers what you need to change the code safely.

## Platforms

The Compose stack (`postgres`, `api`, `ollama`) is written for a host with an NVIDIA GPU. A Mac runs the same API and Postgres containers with Ollama installed natively.

| | Linux, or Windows with WSL2 | macOS |
|---|---|---|
| Ollama | `ollama` Compose service, on the NVIDIA GPU | Native app; containers can't use the Mac's GPU |
| `OLLAMA_BASE_URL` in `.env` | `http://ollama:11434` (default) | `http://host.docker.internal:11434` |
| Start the stack | `docker compose up --build -d` | `docker compose up --build -d postgres api` |
| Pull a model | `docker compose exec ollama ollama pull <model>` | `ollama pull <model>` |
| Context window | `OLLAMA_CONTEXT_LENGTH` in `.env` sets both Ollama and chat | `.env` sets only chat's budget; set the same value on native Ollama |
| Real evals | `docker compose run --rm --build evals` | Add `--no-deps` (see Commands) |

- **Windows:** work inside WSL2, with the checkout in the WSL filesystem. The scripts need bash and symlinks. Install the NVIDIA driver on Windows, not inside WSL.
- **macOS:** name the services when starting the stack. A bare `docker compose up` also starts `ollama`, whose NVIDIA device reservation fails there.
- **Reaching the API from a phone:** the API port binds to `API_BIND_ADDRESS`, default `127.0.0.1`. Set it in `.env` to the host's Tailscale or WireGuard address. Never commit a real address.
- **Mobile development** can happen on a different machine from the API host; the app only needs a URL that reaches the API. iOS builds need a Mac with Xcode. Use `npm ci` unless you mean to change dependencies, so `mobile/package-lock.json` doesn't change by accident.

## Commands

Run from the repo root. Commands are the same on every platform unless noted.

### Setup

```bash
# Python 3.12, to match Docker. Tools live in .venv/bin. Newer versions work but add
# pytest deprecation warnings (seen on 3.14)
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

# Disposable test database. Port 5433 avoids clashing with a local Postgres on 5432
docker run -d --name laia-test-postgres -p 127.0.0.1:5433:5432 \
  -e POSTGRES_USER=laia -e POSTGRES_PASSWORD=laia -e POSTGRES_DB=laia_test postgres:16
```

### Checks

```bash
# Every baseline check at once; compares counts with scripts/check_baseline.json.
# Starts laia-test-postgres if it's stopped. Set LAIA_TEST_DATABASE_URL to use another database.
# Exit 1 on regression, 2 if a check couldn't run. Output in local/check-results/latest/.
# --real adds real evals through the Compose ollama service, so it needs the NVIDIA setup.
scripts/check.sh

# Backend tests
export DATABASE_URL=postgresql+asyncpg://laia:laia@localhost:5433/laia_test
.venv/bin/pytest tests -q
.venv/bin/pytest tests/test_dates.py -q -k weekend

# Lint and types (both clean; keep them that way)
.venv/bin/ruff check .
.venv/bin/mypy

# Mobile (no test runner or linter; typecheck is the only check)
cd mobile && npm ci && npm run typecheck
```

### Evals

```bash
# Validate utterance files only (no database or model)
PYTHONPATH=src .venv/bin/python -m evals.harness.run --dry-run

# No model: exercises seeding, grading and reporting, NOT accuracy.
# conversations.json holds multi-turn conversations and takes the same flags
PYTHONPATH=src .venv/bin/python -m evals.harness.run \
  --utterances evals/utterances/full_suite.json --mock \
  --database-url postgresql+asyncpg://laia:laia@localhost:5433/laia_test

# Real model, with the stack running. Run createdb once. The default suite is conversations.json
docker compose exec postgres createdb -U laia laia_evals
docker compose run --rm --build evals
docker compose run --rm --build evals --utterances evals/utterances/full_suite.json

# Real model on macOS: --no-deps stops Compose from starting the ollama service
docker compose run --rm --build --no-deps evals
```

### Run

```bash
# API on 127.0.0.1:8000 by default; migrations run on container start.
# On macOS, add: postgres api
docker compose up --build -d

# Mobile: install a standalone build on a connected phone (or android:release).
# `npm run ios` / `npm run android` make a debug build and start the dev server
cd mobile && npm ci && npm run ios:release
```

## Destructive commands

Both of these **drop every table** in the database they target:

- **Eval harness:** resets the database before each utterance. It uses `--database-url`, falling back to `DATABASE_URL`, and refuses any database whose name lacks `test` or `eval`. Don't test that guard by pointing the harness at a real database; `test_eval_harness.py` covers it. `Dockerfile.api` doesn't copy `evals/`, so real-model runs use the `evals` Compose service, which mounts it and uses `laia_evals`.
- **pytest:** refuses to start unless the database name contains `test` (`tests/db_guard.py`, checked in `pytest_configure`). `tests/conftest.py` only sets `DATABASE_URL` if it is unset, so an exported value wins over the default, `laia_test` on port 5433. Don't test the guard against a real database; `test_db_guard.py` covers it with a host that can't resolve. `scripts/check.py` applies the same rule before starting the test container.

Before a change that adds a migration, back up the real database with `scripts/backup_db.sh` (read-only; writes `local/backups/`). The API runs migrations when it starts.

`.env` values are ignored by pytest for `DATABASE_URL`. `.env.example` uses host `postgres`, which only resolves inside Compose, so `alembic` and eval commands run outside a container need an explicit `localhost` URL. The Compose `postgres` service publishes no port by default.

## Layout

```text
src/laia/
  main.py                  App factory, request-ID middleware, unauthenticated /healthz
  config.py                Settings from env and .env (cached by get_settings)
  db.py                    Async engine; get_session commits after the request
  api/                     Thin routers: events, assistant, health, auth (X-API-Key)
  chat/                    General chat feature: config, models, store, service, schemas, router
  notifications/           Schedule of reminders and morning summaries for the phone
  orchestrator/pipeline.py NL flow and pending-state handlers (the largest module)
  orchestrator/prompts.py  System prompts for each structured LLM call
  orchestrator/message_text.py  Parsing that fills gaps in model output (quotes, renames, titles)
  schemas/                 Pydantic: REST models, LLM slot models, chat response
  services/calendar.py     All event CRUD; used by both REST and the orchestrator
  services/dates.py        Deterministic date/time resolution
  services/reminders.py    Reminder defaults, limits, firing time, wording, and parsing requests
  services/formatting.py   Day and clock wording shared by replies and notifications
  services/conversation.py In-memory pending state with TTL
  services/ollama.py       Ollama client: structured() for calendar, chat_stream() for chat
alembic/                   Migrations: 001_create_events, 002_add_event_reminders, 003_create_chat_history
tests/                     pytest; tests/fakes.py holds the FakeOllama queue stub
evals/                     Utterance suites, harness, mock model, MODEL_BAKEOFF.md
mobile/                    Expo Router app (SDK 58): chat, assistant, calendar, settings, notifications
postman/                   API collection
scripts/                   Baseline checks, chat log reader, CLI chat client, container entrypoint
local/                     Gitignored: check results and chat debug logs
```

`Dockerfile.api` is the runtime image. `Dockerfile` is a separate dev/agent image.

## How a calendar message flows

`Orchestrator.handle` in `pipeline.py`:

1. **Pending state goes first.** If the conversation has a pending confirmation, disambiguation or slot clarification, the message is treated as the answer to it and is not reclassified.
2. **Classify** the message into a `CommandName` (LLM call).
3. **Fill slots** for that command (LLM call). The model returns date and time *expressions* such as "next Tuesday", never timestamps.
4. **Resolve dates** in Python with `resolve_event_bounds` or `resolve_range`.
5. **Act, ask, or refuse**, returning `ChatResponse` with `action`, `pending`, or neither.

Classify and first-pass slot calls also see recent turns and "Recent events" as background (`prompts.render_conversation`). Patch, confirmation and choice calls deliberately don't.

Per-command behavior:

- **Update** makes three LLM calls in total: classify, locate the event, then extract the patch with the event as context.
- **Delete** always goes through a yes/no confirmation.
- **Get, update and delete** ask the user to choose when several events match.
- **Create follow-ups** can skip the LLM for short time, all-day and title replies.
- **Which-event and what-to-change follow-ups** apply to get, update and delete. A reply that matches nothing is reprocessed as a new request.
- **Numeric list choices** resolve in code, without the LLM.
- **Reminders** ride on create and update through three optional slots: `reminder_minutes_before`, `reminder_time_expression` (a clock phrase such as "6pm the day before") and `reminder_off`. `resolve_reminder` turns them into the stored value in code. "Remind me to X" asks for a new event; "remind me N before <event>" is an update. A reminder that doesn't fit the event is reported, never asked about: a follow-up like "6pm" would be read as the event's time. On create, the event keeps the default reminder; on update, nothing changes unless something else was asked for.

## Rules to preserve

- **Deletes never run without confirmation.** A silent wrong write fails the eval bar (the target is zero).
- **Dates are resolved in code.** Don't ask the model for ISO timestamps or put date arithmetic in prompts.
- **Ask, don't guess.** Ambiguous requests become a clarification. `multi_intent` is refused, not partly executed.
- **One calendar path.** REST and the assistant both go through `CalendarService`.
- **Validate model output.** All of it passes through Pydantic before any write. Don't add JSON repair or use model confidence scores.
- **Event text is untrusted.** Titles and quoted text are data, not instructions, in every prompt.
- **Ollama stays private.** It has no auth, so don't publish its container port, and leave a native install listening on localhost only. The API binds to `127.0.0.1` unless `.env` sets `API_BIND_ADDRESS`.

## General chat (`src/laia/chat/`)

A self-contained feature package, the pattern for new features. It shares only infrastructure (auth, `OllamaClient`, `main.py`) with the calendar code.

### Structure

- **Keep features apart.** Chat never imports from `laia.orchestrator`, and the orchestrator never imports from chat. A change to one must not need a change to the other.
- **`ChatService.stream()` is the core.** It yields `ChatStarted`, `ChatDelta`s and `ChatCompleted`. `reply()` collects it for the JSON endpoint. A future SSE endpoint should relay `stream()`, not reimplement it.
- **History is written only after a complete, non-empty reply**, as one `append_exchange`. A failed or abandoned stream records nothing.
- **History lives in Postgres** (`chat_conversations`, `chat_messages`; ORM in `chat/models.py`, not `laia/models/`) behind the `ChatHistoryStore` Protocol. `PostgresChatHistoryStore` is the only implementation; `get_chat_store()` is a FastAPI dependency. It is kept until the user deletes it: no TTL, no cap.
- **The store opens its own short transactions** from `async_session_factory`, never `get_session`, which would hold a transaction open for a reply that can take minutes. A database error becomes 503, and nothing is stored, so the client can resend.
- **Message order is `chat_messages.seq`,** an identity column; timestamps can tie. `append_exchange` flushes the user message before the reply so the order is right.
- **Reasoning is stored with assistant replies but never sent back to the model.** `recent_turns`, which feeds the prompt, doesn't select the column; `test_thinking_is_stored_but_never_in_the_reply_or_the_prompt` checks it. `CHAT_STORE_REASONING=false` discards it. The POST response and the conversation endpoints return what was stored.
- **Conversation endpoints:** `GET /api/chat/conversations` (newest first, opaque `cursor` over `(updated_at, id)`), `GET` and `DELETE /api/chat/conversations/{id}`. An unknown `conversation_id` on `POST /api/chat` starts a conversation with that id, so a reply still being written when its conversation is deleted recreates it with just that exchange. Titles are the first user message, cut by code.
- **Chat history uses native role messages**, unlike calendar prompts, which JSON-encode history into one prompt. That's deliberate: chat has no structured output to protect.
- **Tests use `tests/chat_fakes.py` (`FakeChatModel`, `seed_conversation`)**, not the calendar's `FakeOllama`. Store, service and API tests run against the real store on the test database through the `chat_store` fixture; there is no in-memory store. `test_chat_api.py` overrides both `get_chat_store` and `get_chat_service`.

### Settings

- **Settings are `ChatSettings` with prefix `CHAT_`**, separate from core `Settings`. An empty variable counts as unset (`env_ignore_empty`), so `docker-compose.yml` passes each as `${CHAT_X:-}` and defaults live only in `chat/config.py`. A new `CHAT_*` setting needs a line there too.
- **`ChatSettings` sets `hide_input_in_errors`.** It reads every key in `.env`, so without it a model-level validation error prints `LAIA_API_KEY`. Tests build it with `_env_file=None` so a developer's `.env` can't change results.
- **The system prompt's `{model}` is filled in by `ChatSettings.rendered_system_prompt()`** with `resolved_model()`, so it names the model actually answering. It's a plain replace, not `str.format`, so a custom `CHAT_SYSTEM_PROMPT` may contain other braces. Write the prompt as adjacent string literals with explicit `\n`, so wrapping the source never changes what the model sees.

### Context window and reply length

- **The context window is budgeted in `chat/budget.py`.** The prompt gets `CHAT_CONTEXT_TOKENS − CHAT_MAX_TOKENS`, and history is trimmed newest-first to fit. A message that can't fit raises `ChatInputTooLong` (413) before any model call. Tokens are estimated at 3 characters each plus 8 per message, which erred high in live tests (estimate 183 against 124 real).
- **Chat's context size must match Ollama's.** Compose sets `CHAT_CONTEXT_TOKENS` from the same `OLLAMA_CONTEXT_LENGTH` it gives the `ollama` service; a native Ollama needs the value set separately. Don't send a chat-specific `num_ctx`: a context size that differs from the calendar's makes Ollama reload the model on every switch.
- **`OLLAMA_CONTEXT_LENGTH` defaults to 16384 so Continue works.** The cut-off reply must fit the prompt budget. At 8192, a reply cut off at the full 4,096 tokens was trimmed from history, and Continue arrived with no context (tested live). qwen3.5:9b caches keys and values in only 8 of its 32 layers (4 KV heads × 256 wide, f16): 32 KiB per token, so 16384 costs 512 MiB, measured +249 MiB over 8192. A model with every layer attending costs far more per token (qwen2.5:7b: about 56 KiB).
- **Always send `think`.** Ollama turns thinking on by default for models that support it (qwen3.5 does). The trace comes back in `message.thinking`, never in `content`, but costs 10 to 20 times the tokens. `CHAT_MAX_TOKENS` must cover thinking plus the reply. The service stores the trace with the reply (unless `CHAT_STORE_REASONING=false`) and keeps it out of later prompts.
- **Truncated replies are kept.** A reply that stops at `CHAT_MAX_TOKENS` (`done_reason: "length"`) is returned with `truncated: true` and stored with `ChatTurn.truncated`. This is a deliberate product choice: a partial reply beats a failure. Only an empty reply (thinking used the whole budget) fails with 502.
- **Long replies degenerate.** Both 4,096-token test replies ended in lists of loose words. The model's own `presence_penalty` of 1.5 is a suspect, but this isn't confirmed.

### Debug log

- **It is opt-in (`CHAT_DEBUG_LOG`) and separate from `LOG_LEVEL`,** because it puts full conversations and reasoning on disk. Keep it that way. The INFO `chat_reply` line holds no message text; its `history_ms` and `store_ms` give the database's share of `latency_ms`.
- **`chat/debug_log.py` writes one record per request, whatever the outcome.** `stream()` fills a `ChatDebugRecord` and writes it in a `finally`. Outcomes are `completed`, `truncated`, `too_long`, `failed` and `abandoned`. A client disconnect arrives as `GeneratorExit` or `CancelledError`, which aren't `Exception`s, so it keeps the default `abandoned`.
- **`reply()` wraps `stream()` in `aclosing`** so the record is written straight away, not at garbage collection. Recording is synchronous and never raises, because it runs while a request may be cancelled.
- **Read the logs with `scripts/chat_log.py`.** Tests use `MemoryRecorder`.

## Gotchas

### Dates

- **All-day `end_at` is an exclusive next midnight.** A one-day event on July 14 ends at July 15 00:00 local. Labels show the inclusive last day, and `CalendarService._normalize_bounds` keeps an end that is already midnight. Getting this wrong shifts events by a day.
- **`dateparser` needs a naive base.** `_parse_expression` passes local wall-clock time because a timezone-aware `RELATIVE_BASE` misparses bare times such as "2pm". Pass `now=` to make date code deterministic in tests.
- **Update dates choose their anchor by type.** "Tomorrow" and "Friday" count from today. Calendar dates count from the event, so "move the end to July 20" stays in its year, and so does a bare weekday in an end-only change ("end on Monday"). See `_resolve_update_bounds`.
- **A part of the day is not a time.** "morning", "this evening" or "tonight" with no clock time raises a clarification in `resolve_event_bounds` instead of dateparser's guess (9:00 for "morning"). Creates first take a single explicit clock time from the message (`_fill_vague_time`).

### Conversation state and finding events

- **Conversation state is per-process memory.** Restarts drop history and pending state, and more than one uvicorn worker would break follow-ups.
- **Two timers apply.** Pending workflows expire after `CONVERSATION_TTL_MINUTES`, and history and recent events after `CONVERSATION_HISTORY_TTL_MINUTES`. A late "yes" gets classified as a new message, so it can't act on a stale question.
- **The model refers to events as `E1`, `E2`, never by UUID.** Code maps these through `ConversationState.recent_events`. A named event beats a reference, and an unknown reference is ignored. See `_find_target`.
- **History is data.** Turns and labels are JSON-encoded onto one line in prompts so they can't pose as a new section. Keep it that way, and keep the current message under the final `User message:` heading.
- **Ordinals beat a name the model took from history.** Real models miscount lists, so with a list on record, `_find_target` ignores the model's query unless those words are in the user's own message.
- **Ordinals count through `listed_events`, not `recent_events`.** `listed_events` is the last list shown and keeps its positions through writes and deletes. `recent_events` shrinks to whichever event was just touched, so counting through it would hit the wrong event.
- **Lookups must not fail open.** `_resolve_candidates` returns `targeted=False` when nothing identifies an event, and callers must ask which event instead of searching with no filter.
- **Keep the user's request through follow-ups.** `original_message` carries it across "which event?" and disambiguation, so patch extraction never sees a reply like "1".
- **Parsing in `message_text.py` only fills gaps.** The model's slots still come first, except that an explicitly quoted new title is taken verbatim.

### Reminders and notifications

- **`reminder_minutes_before` means two things.** On a timed event it is real minutes before the start. On an all-day event it is minutes before the event's local midnight start, always on the day before (1 to 1440; 720 is 12:00 PM), counted in clock time so DST doesn't move it. NULL is off. See `laia/services/reminders.py`.
- **Defaults come from `CalendarService`,** so REST, the assistant and eval seeds all get them. Leaving the field out of `EventCreate` means the default; `null` means off (`model_fields_set` tells them apart). Switching between timed and all-day resets the reminder to the new default unless it is off.
- **The model sees the reminder in words.** `_event_to_snapshot` replaces the number with `"reminder": "30 minutes before"` in the update prompt, because the number means different things on the two event types and the model would echo it back.
- **Create and update replies give the reminder inside the sentence** ("…, with a reminder 30 minutes before."). Replies become history in later prompts, and a separate `Reminder: 30 minutes before` line led `qwen3.5:9b` to copy it into the next patch and drop the `event_ref` it needed (`conv_create_then_it`). Event details keep the line alongside Location and Description. Test wording changes with real evals.
- **The server decides what the phone schedules.** `GET /api/notifications/schedule` returns the nearest reminders and morning summaries, with their text, for the phone's timezone. The phone replaces everything it had at each sync. Summary and notification wording live in `notifications/service.py`, not on the phone.
- **Summaries count every event on the day:** all-day events on each of their own dates (wherever the phone is), and timed events that overlap the phone's day. Only a timed event can be named as the first.

### Database

- **Services flush; they don't commit.** `get_session` commits after the request.
- **Tests build the schema with `Base.metadata.create_all`, not Alembic.** A model change without a migration still passes tests and breaks deployment. Write the migration by hand alongside it.

### Evals and logs

- **Compose evals run `src/` from the image but `evals/` from the checkout.** `evals/` is mounted, so harness changes apply at once, while pipeline changes need `--build`. Pass `--build` on the first eval run after pulling, or results mix new grading with old code.
- **Search logs for `fallback helper=` to see when `message_text.py` changed an outcome.** These `INFO` lines hold no user text. A helper that fires often usually means the prompt needs fixing.
- **Set `LOG_LEVEL=DEBUG` to see what the model returned.** Each structured response is logged, including event text.

### Mobile

- **Mobile types are hand-written.** When a response schema changes, update `mobile/src/api/types.ts` too. Chat's types live in `mobile/src/features/chat/api.ts` and mirror `src/laia/chat/schemas.py`.
- **Mobile features go in `mobile/src/features/<name>/`,** like `chat/`, with a one-line route file in `app/`. They share the client, theme and components in `src/` but not each other's code. The **Chat** tab is general chat; the calendar assistant is the **Assistant** tab (`app/(tabs)/assistant.tsx`).
- **Cancelling a chat on the phone doesn't stop the server.** A non-streaming request runs to completion and its exchange still lands in history. The screen says so.
- **The phone's chat cache is a copy** (`mobile/src/features/chat/cache.ts`, `expo-file-system`). The server is the source of truth: the cache refreshes whenever the server answers, a 404 removes a conversation, and a different host URL wipes it. Cache errors are swallowed, so chat works without it. `ChatScreen` reopens `lastOpenId` at launch, and History opens a chat with `/chat?open=<id>`. The cancelled reply above isn't in the phone's copy until the conversation is reopened.
- **The app needs its own build, not Expo Go.** `react-native-enriched-markdown` has native code. `mobile/ios` and `mobile/android` are generated and gitignored, so make native changes in `app.json`. SDK upgrades no longer depend on the store version of Expo Go, but check the library's React Native compatibility table first.
- **Chat replies are untrusted Markdown.** `MarkdownReply.tsx` never loads images, since a reply could use one to make the phone contact any server, and opens only `http`, `https` and `mailto` links. Image blocking works only with `flavor="github"`; keep it.
- **Markdown extras are off in `package.json`** (`enriched-markdown`: code highlighting, math, video). Turning one on makes `npm install` download native assets and needs a rebuild. Math also needs `latexMath` in `MarkdownReply.tsx`.
- **Notifications are local only.** `app.json` sets `enableRemoteNotifications: false` on the `expo-notifications` plugin; without it the plugin adds the `aps-environment` entitlement, which a free Apple ID can't sign. Android doesn't get exact-alarm permission, so delivery can be a few minutes late.
- **Typed routes are generated** into `.expo/types` (gitignored) by `expo start`. After adding a route, start the dev server once or `npm run typecheck` rejects the new path.
- **Standalone builds block plain HTTP by default.** `app.json` lists the allowed iOS ranges under `NSExceptionDomains` and sets `usesCleartextTraffic` for Android. Without these the app can't reach the API over Tailscale.

## Testing conventions

- Orchestrator tests use `FakeOllama`, a strict queue: enqueue one response per expected LLM call, in order. A classify-then-update path needs three. Running out of responses or returning the wrong schema raises an error.
- Evals grade against the database, so a pending clarification doesn't count as an action. Date expectations are relative to the run date; don't hard-code dates that will go stale.
- Conversations in `evals/utterances/conversations.json` declare each turn's database changes under `writes`, keyed by seed title or an earlier create's `as`. Any undeclared change counts as a silent wrong write. Seeds `tomorrow_list` and `hostile_title` exist for these.
- Reminders are graded too: `expect_reminder` on a single utterance, and `reminder` in a conversation's `writes`, both in stored minutes (`null` for off). `reminder_minutes_before` is in the write snapshot, so an undeclared reminder change is a silent wrong write.
- When adding an utterance, set `expected_command` plus the relevant `expect_*` fields, and a `seed` (`standard`, `two_dentists`, `pending_delete`) if it refers to existing events. Grading is described in `README.md`.
- A `--mock` pass only shows the harness works. `evals/harness/mock_model.py` is tuned to these utterances, so a change to it can't demonstrate better model behavior. Measuring accuracy needs real Ollama.

## Style

- Python 3.12 target, full type hints, async SQLAlchemy 2.0, Pydantic v2.
- Ruff with line length 100. `pipeline.py`, `prompts.py`, `api/events.py`, tests and evals are exempt from E501.
- Dependencies live in `requirements*.txt`. `pyproject.toml` has `dependencies = []`, so `pip install .` alone won't install them.
- The default model is `qwen2.5:7b`. `OLLAMA_MODEL` in `.env` overrides it, so record which model produced any real eval result.
- The API always uses the `two_call` pipeline. `single_call` is reachable only from the eval harness (`evals/MODEL_BAKEOFF.md`).

## Baseline (2026-12-13)

| Check | Result |
|-------|--------|
| `pytest` | 530 passed |
| `ruff check .` | Clean |
| `mypy` (strict) | Clean |
| Mobile `typecheck` | Clean |
| Evals `--mock`, full suite | 136/136, 0 silent wrong writes |
| Evals `--mock`, conversations | 19/19, 0 silent wrong writes |
| Evals on real model, full suite | `qwen3.5:9b` on `event-notification`: 136/136, 0 silent wrong writes |
| Evals on real model, conversations | `qwen3.5:9b` on `event-notification`: 18/19, 0 silent wrong writes (`conv_all_day_reminder` turn 2, "Remind me at 7pm the night before instead": the model returned no `event_ref`, so LAIA asked which event) |

Real-model results come from the NVIDIA setup and depend on the model, so compare like with like.

There is no CI, so run `scripts/check.sh` yourself. Errors outside this baseline are new. The tracked `scripts/check_baseline.json` holds the failure and error counts in machine-readable form and is what `check.sh` compares against. When a count improves, run `check.sh --update-baseline` and update this table to match.

## Known bugs

Found in the `event-notification` review (2026-12-13). Not fixed yet.

1. **All-day reminders asked for on the event's own day move silently to the day before.** The all-day branch of `resolve_reminder` (`services/reminders.py`) maps any clock time to the day before: "8am that morning" and "8am on the day" store 960 (8:00 AM the day before). That is a silent wrong write. Phrases naming the event's own day should raise `ReminderError`. Add utterances for them.
2. **"Midnight the night before" on an all-day event fires about 24 hours early.** It stores 1440 (midnight at the *start* of the day before). The midnight meant equals the event's start, which the 1-minute minimum forbids. Raise `ReminderError` or map it to 11:59 PM.
3. **Clock-time reminders on timed events are stored as an offset.** "6pm the night before" on a 9am event stores 900 and is read back as "15 hours before". Moving the event moves the reminder's clock time with it. This is a limit of the single integer column (see "Extensibility to settle in step 2" in `ROADMAP.md`).
4. **A failed sync can leave the phone with part of its notifications.** `replaceScheduled` (`mobile/src/features/reminders/notifications.ts`) cancels everything, then schedules items one at a time. If scheduling throws partway through, only some stay scheduled. The comment in `ReminderSyncContext` saying it keeps what is scheduled holds only when the fetch fails. The Calendar tab also syncs on every load, including each search.
5. **Conflicting reminder slots are resolved silently.** When the model sets more than one of `reminder_off`, `reminder_time_expression` and `reminder_minutes_before`, `resolve_reminder` picks one: off beats a clock time, which beats minutes. Under "Ask, don't guess", that should be a clarification, or at least a validator on the slot models.

## Planned work

The build order, design notes for planned features (chat tools, web search, retrieval, memory, briefings, email, text-to-speech) and the rules for untrusted content are in `ROADMAP.md`. Read it before starting a new feature or adding a chat tool.
