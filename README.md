# LAIA

LAIA (Local AI Assistant) is a self-hosted assistant that runs on a desktop machine, uses local open-source models via Ollama, and exposes a secure localhost API for calendar management through REST and natural language.

## MVP features

- Docker Compose stack: `api`, `postgres`, `ollama`
- Calendar REST CRUD (`/api/events`)
- Natural-language assistant (`POST /api/assistant/chat`)
- General chat with the local model (`POST /api/chat`)
- Event reminders and a morning summary, delivered as local notifications on the phone
- Structured LLM outputs validated with Pydantic
- Deterministic relative-date resolution in Python
- Clarification, disambiguation, and delete confirmation flows
- NL evaluation harness with persisted JSONL results

## Quick start (Linux GPU target)

Requirements: Docker, Docker Compose, NVIDIA driver, `nvidia-container-toolkit`.

```bash
cp .env.example .env
# edit LAIA_API_KEY and LAIA_TIMEZONE

docker compose up --build -d

# Pull a model into the internal Ollama service (no host port published)
docker compose exec ollama ollama pull qwen2.5:7b

# Health
curl -s http://127.0.0.1:8000/healthz
curl -s -H "X-API-Key: $LAIA_API_KEY" http://127.0.0.1:8000/api/health/ollama
```

The API binds to `127.0.0.1:8000` by default. To reach it from another device, set `API_BIND_ADDRESS` in `.env`, for example to the host's Tailscale address. Ollama is reachable by the API on the Docker network and is **not** published on the host.

### GPU for Ollama

The `ollama` service reserves one NVIDIA GPU by default. On a Linux host without one, remove the `deploy` block under `ollama` in `docker-compose.yml`, or the service won't start. On a Mac, use the setup below instead.

## macOS / API-only

Containers on a Mac can't use its GPU, so run only the API and Postgres in Compose.

1. Install Ollama natively and run `ollama pull qwen2.5:7b`, or point at a remote GPU host.
2. Set in `.env`:

   ```bash
   OLLAMA_BASE_URL=http://host.docker.internal:11434
   OLLAMA_MODEL=qwen2.5:7b
   ```

3. Set the context length on native Ollama to match `OLLAMA_CONTEXT_LENGTH` (16384 by default). Compose can't set it there.
4. Start the two services by name. A bare `docker compose up` also starts `ollama`, which needs an NVIDIA GPU:

   ```bash
   docker compose up --build -d postgres api
   ```

## Authentication

All `/api/*` endpoints (except `/healthz`) require:

```http
X-API-Key: <LAIA_API_KEY>
```

## REST calendar API

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/events` | Create event |
| GET | `/api/events?q=&start=&end=` | Search events |
| GET | `/api/events/{id}` | Get event |
| PATCH | `/api/events/{id}` | Update event |
| DELETE | `/api/events/{id}` | Delete event |
| GET | `/api/notifications/schedule?tz=&summary_time=&limit=` | Reminders and summaries for the phone to schedule |

Example:

```bash
curl -s -X POST http://127.0.0.1:8000/api/events \
  -H "X-API-Key: $LAIA_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Dentist appointment",
    "start_at": "2026-07-14T14:00:00-05:00",
    "end_at": "2026-07-14T15:00:00-05:00",
    "timezone": "America/Chicago",
    "all_day": false
  }'
```

### Reminders

Each event has `reminder_minutes_before`. Leave it out when creating an event to get the default, or send `null` for no reminder:

- **Timed events:** minutes before the start. The default is 30.
- **All-day events:** the reminder goes off the day before, at a clock time in the event's timezone. The value counts back from the event's midnight start, so the default, 720, is 12:00 PM the day before. It must be 1 to 1440.

Switching an event between timed and all-day resets its reminder to the new type's default, unless the reminder is off. Responses also carry `reminder_at`, when the reminder fires.

`GET /api/notifications/schedule` returns the next reminders and morning summaries, soonest first, for the phone to schedule. `tz` is the phone's IANA timezone, and `summary_time` (`HH:MM`) is when summaries go off; leave it out for no summaries. `limit` is at most 64, the most notifications iOS keeps pending for one app.

## Assistant chat

```bash
curl -s -X POST http://127.0.0.1:8000/api/assistant/chat \
  -H "X-API-Key: $LAIA_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"message": "Create a dentist appointment next Tuesday at 2pm"}'
```

The assistant also sets reminders: "add a haircut Friday at 2pm and remind me an hour before", "remind me at 6pm the day before Mom's birthday", or "turn off the reminder for my flight".

Conversation state supports clarification, disambiguation, and delete confirmation via `conversation_id`. It also keeps recent history and the events just discussed, so follow-ups like "rename it" work. This state lives in memory, so restarting the API clears it.

## General chat

Open-ended conversation with the local model, separate from the calendar assistant: it never creates or changes events.

```bash
curl -s -X POST http://127.0.0.1:8000/api/chat \
  -H "X-API-Key: $LAIA_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"message": "Explain what a vector database is in two sentences"}'
```

The response is:

```json
{"conversation_id": "chat_...", "reply": "...", "truncated": false,
 "user_message_id": "<uuid>", "message_id": "<uuid>", "reasoning": null}
```

Send `conversation_id` back to continue the conversation. Set `"think": true` on a request to have the model reason before replying: better on hard questions, but roughly 10 times slower. The reasoning comes back in `reasoning` and is stored with the reply, but is never sent back to the model. Set `CHAT_STORE_REASONING=false` to discard it.

The prompt and the reply share the model's context window (`OLLAMA_CONTEXT_LENGTH`, 16384 tokens by default), with `CHAT_MAX_TOKENS` of it reserved for the reply:

- Older history is left out when it doesn't fit, newest turns kept.
- A message too long to fit on its own returns 413, saying about how many characters fit.
- A reply that reaches `CHAT_MAX_TOKENS` stops mid-way. It is still returned, with `"truncated": true`, and kept in history.
- If the model fails, the endpoint returns 502.

Chat history is stored in Postgres and kept until you delete it, so it survives restarts and is included in [backups](#backup-and-restore):

| Request | Result |
|---|---|
| `GET /api/chat/conversations?limit=50` | Conversations, most recently active first, titled by their first message. Pass `next_cursor` back as `cursor` for older ones |
| `GET /api/chat/conversations/{id}` | One conversation with every message, reasoning included |
| `DELETE /api/chat/conversations/{id}` | Deletes it and its messages (204) |

If the database is unreachable, chat returns 503 and stores nothing.

### Chat debug log

For diagnosing replies and tuning prompts, set `CHAT_DEBUG_LOG=true`. Each chat request then adds one JSON line to `local/logs/chat/chat-YYYY-MM-DD.jsonl`, failed and abandoned requests included. A line holds the exact prompt sent to the model after history trimming, the reply, the model's reasoning, token counts, latency and the outcome.

The files contain everything said in chat, so the log is off by default, and `local/` is gitignored. Compose mounts `./local/logs` into the API container. Create the folder as your own user before starting, or Docker creates it owned by root:

```bash
mkdir -p local/logs/chat
```

The log files themselves are owned by root, but you can delete them because you own the folder. Read them with the reader script, which needs only `python3`:

```bash
python3 scripts/chat_log.py --list              # conversations in the newest file
python3 scripts/chat_log.py -c chat_4a37        # one conversation, reasoning included
python3 scripts/chat_log.py -c chat_4a37 --prompt   # plus the exact prompt each time
python3 scripts/chat_log.py --all --failures    # requests that didn't complete
```

### Optional CLI

```bash
PYTHONPATH=src python scripts/laia_chat.py -i
# or
PYTHONPATH=src python scripts/laia_chat.py "What do I have tomorrow?"
```

## Backup and restore

The database holds your events and chat history. Back it up from the running stack:

```bash
scripts/backup_db.sh            # writes local/backups/laia-<timestamp>.dump
scripts/backup_db.sh --keep 14  # also deletes all but the 14 newest dumps
```

Dumps are compressed `pg_dump` files, readable only by you. They contain every conversation, so keep them private. The script prints the restore command; restoring replaces the database's current contents:

```bash
docker compose stop api
docker compose exec -T postgres pg_restore -U laia -d laia --clean --if-exists --no-owner <local/backups/laia-<timestamp>.dump
docker compose start api
```

Take a backup before pulling changes that add a migration: the API applies migrations when it starts.

## Postman

Import [`postman/LAIA.postman_collection.json`](postman/LAIA.postman_collection.json).

## Tests

```bash
# Disposable test database (see CLAUDE.md); the tests use it by default
docker run -d --name laia-test-postgres -p 127.0.0.1:5433:5432 \
  -e POSTGRES_USER=laia -e POSTGRES_PASSWORD=laia -e POSTGRES_DB=laia_test postgres:16
.venv/bin/pytest tests -q
```

The tests drop every table in `DATABASE_URL`, which defaults to `laia_test` on port 5433. pytest refuses to start if the database's name doesn't contain `test`, so an exported URL for the real database can't be wiped.

### All checks at once

There is no CI. `scripts/check.sh` runs pytest, ruff, mypy, the mobile typecheck and both mock eval suites, then compares each count with `scripts/check_baseline.json`:

```bash
scripts/check.sh                    # about 30 seconds
scripts/check.sh --real             # also real-model evals, on the GPU host (minutes)
scripts/check.sh --update-baseline  # accept the measured counts as the new baseline
```

- **Exit status:** 0 when nothing is worse than the baseline, 1 on a regression, 2 when a check couldn't run.
- **Saved output:** every tool's output, pytest's JUnit XML and a `summary.md` go to `local/check-results/<time>-<commit>/`, with `latest` pointing at the newest run.
- **Test database:** pytest drops every table in it. The default is `laia_test` on port 5433, the `laia-test-postgres` container, which the script starts if it's stopped. Set `LAIA_TEST_DATABASE_URL` to use another; its name must contain `test`.
- **Mobile typecheck:** skipped, with a note, when `mobile/node_modules` isn't installed. Use `npm ci` to install it, which never changes `package-lock.json`.
- **Improvements:** when a count beats the baseline (a lint error fixed, say), run `--update-baseline` and commit the file, so the improvement can't slip back unnoticed.

## Evaluation

Utterance sets:

- `evals/utterances/phase3_create_search.json` (≥50 create/search)
- `evals/utterances/full_suite.json` (≥100 across all commands)
- `evals/utterances/conversations.json` (multi-turn conversations)

The harness drops every table in its target database, so it refuses any database
whose name doesn't contain `test` or `eval`.

```bash
PYTHONPATH=src python -m evals.harness.run --dry-run

# Harness smoke run without a live Ollama (deterministic heuristics, not accuracy):
PYTHONPATH=src python -m evals.harness.run \
  --utterances evals/utterances/full_suite.json --mock \
  --database-url postgresql+asyncpg://laia:laia@localhost:5432/laia_test
```

To measure a real model, run the `evals` Compose service on the GPU host. It uses
its own `laia_evals` database, so create that once:

```bash
docker compose exec postgres createdb -U laia laia_evals

# Conversations (the default)
docker compose run --rm --build evals

# Any other suite
docker compose run --rm evals --utterances evals/utterances/full_suite.json
```

Results land in `evals/results/` on the host.

Each utterance runs against a freshly reset database. Utterances that reference
existing events declare a `seed` fixture (`standard`, `two_dentists`,
`pending_delete`); seeded rows and all date-relative expectations
("tomorrow", "next Tuesday", "this weekend", "in two hours", "end of the
month") are resolved **relative to the run date**, so the suite stays valid
whenever it is executed.

Grading is strict:

- `expect_action: true` requires the command to actually execute (a pending
  clarification does not count) and verifies `expected_title_contains`,
  `expect_all_day`, and the run-date-relative `expected_start` against the
  database row.
- `expect_pending_type` requires the pending to be for the expected command;
  delete confirmations are checked against the target event.
- Searches verify `expect_min_results` / `expected_result_titles`.
- `none` / `unclear` / `multi_intent` must produce neither an action nor a
  pending calendar workflow.
- Any executed write the utterance did not call for (including a delete after
  the user answers "no") is counted as a `silent_wrong_write`. So is a create or
  update of the expected command that wrote the wrong title, all-day flag or start.

In a conversation, each turn can use the same fields, and also declares its
database changes under `writes` (`create`, `update`, `delete`). The turn's database
changes must match them exactly: touching another event, writing the wrong values,
or changing an undeclared field is a `silent_wrong_write`. A conversation stops at
its first failed turn. Each turn, and each full-suite utterance, records which
`message_text.py` fallbacks fired and what the model returned.

See [`evals/MODEL_BAKEOFF.md`](evals/MODEL_BAKEOFF.md) for model comparison steps.

Results are written to `evals/results/*.jsonl` with a per-category breakdown in
the accompanying `*.summary.json`.

## Environment variables

| Variable | Description |
|----------|-------------|
| `LAIA_API_KEY` | Single MVP API key |
| `DATABASE_URL` | Postgres URL (`postgresql+asyncpg://...`) |
| `OLLAMA_BASE_URL` | Usually `http://ollama:11434` in Compose |
| `OLLAMA_MODEL` | Selected model after bakeoff |
| `LAIA_TIMEZONE` | Default IANA timezone |
| `CONVERSATION_TTL_MINUTES` | Pending clarification/confirmation TTL (default 15) |
| `CONVERSATION_HISTORY_TTL_MINUTES` | Idle conversation history TTL (default 720) |
| `LOG_LEVEL` | Default `INFO` |
| `CHAT_MODEL` | Model for `/api/chat`; unset uses `OLLAMA_MODEL` |
| `CHAT_TEMPERATURE` | Sampling temperature; unset uses the model's own default |
| `CHAT_THINK` | Reason before replying by default (default `false`) |
| `CHAT_MAX_TOKENS` | Output budget per reply, thinking included (default 4096) |
| `OLLAMA_CONTEXT_LENGTH` | Context window, set on Ollama and passed to chat as `CHAT_CONTEXT_TOKENS` (default 16384) |
| `CHAT_HISTORY_TURNS` | Stored turns sent with each message (default 20) |
| `CHAT_STORE_REASONING` | Keep each reply's reasoning in chat history (default `true`) |
| `CHAT_SYSTEM_PROMPT` | Replaces the default chat system prompt |
| `CHAT_DEBUG_LOG` | Write full chat requests to `local/logs/chat` (default `false`) |

## Project layout

```text
src/laia/          FastAPI app, services, orchestrator
alembic/           Migrations
tests/             Unit + integration tests
evals/             Utterances + harness
postman/           Manual API collection
mobile/            Expo React Native client
docker-compose.yml api + postgres + ollama
Dockerfile.api     Runtime API image
Dockerfile         Dev/agent image (unchanged)
```

## MVP acceptance checklist

1. `docker compose up` starts API, Postgres, and Ollama on the Linux GPU target
2. Ollama reachable by API, not exposed on a host port
3. All five REST operations covered by integration tests
4. `/api/assistant/chat` supports create/search/get/update/delete
5. Clarification + confirmation via `conversation_id`
6. Deletes require confirmation
7. Updates use resolved event context before patch extraction
8. Relative dates resolved in Python (`laia.services.dates`)
9. ≥100 NL eval utterances by Phase 4 set
10. Eval results persisted as JSONL
11. Full-command eval ≥80% on GPU host (run harness to measure)
12. Create/search eval ≥85% on GPU host
13. Zero silent wrong writes in eval runs
14. Simple NL p95 ≤8s on target hardware
15. README + Postman sufficient for a fresh local run

## Mobile client

An Expo React Native client lives in [`mobile/`](mobile/). It connects to the LAIA API over Tailscale/WireGuard, and schedules reminders and the morning summary as local notifications. See [`mobile/README.md`](mobile/README.md).

## Out of scope (MVP)

Custom tunnels/P2P, external calendar sync, recurring events, multi-user auth, STT/TTS, filesystem tools, job queues, multi-intent execution.
