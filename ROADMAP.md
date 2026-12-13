# LAIA roadmap

Planned features, their build order, and the design rules they share. Known bugs and the rules for the code as it stands are in `CLAUDE.md`.

## Planned work

Build in this order. Every step from 2 on follows "Untrusted content and tools" below.

1. **Chat history in Postgres,** behind `ChatHistoryStore`, with stable message IDs and endpoints to list and delete conversations.
   - The store uses its own short transactions. `get_session` would hold one open for the whole reply, which can take minutes.
   - First add a database backup script, and give pytest the database-name guard the eval harness has.
   - **Reasoning stored with that history.** Keep each reply's thinking trace so the mobile chat can offer "View reasoning". Exclude it from the turns sent back to the model as context.
   - **Mobile chat:** copy a reply to the clipboard (needs `expo-clipboard`), and conversations saved on the device and synced from database history once that exists.
2. **Tool support and trust rules,** before any tool exists.
   - `chat_stream()` sends no `tools` and ignores tool calls, and `ChatService.stream()` treats a reply with no text as a failure. Fix both.
   - Settle the items under "Extensibility to settle in step 2" below. At least the calendar handoff (structured outcome, waiting questions, chat context) and the server-side change signal come before the first tool that writes.
   - Enforce the rules in "Untrusted content and tools" in code, not in prompts.
   - Tool choice needs its own eval suite (right tool, right arguments, no tool when none is needed), run on the real model. The model must support tool calling (`ollama show <model>`). `qwen3.5:9b` does; check before relying on the default `qwen2.5:7b`.
3. **Web search through self-hosted SearXNG,** the first tool. It writes nothing, so it tests tool calling before any tool can write.
   - SearXNG is another Compose service with its JSON output turned on. Like Ollama, it publishes no port.
   - Page text comes from fetched HTML through an extractor such as `trafilatura`, capped in size and time.
   - Fetch only URLs from search results or typed by the user, never URLs the model builds, so a page can't make it send private data out in a URL.
   - The fetcher runs inside the Compose network and could reach `ollama` (no auth) or `postgres`. Block private, loopback and link-local addresses after DNS lookup and again on every redirect.
   - Cap query length. Show the queries sent and the sources fetched with the reply. Code attaches the sources, not links the model writes.
   - Results are untrusted data with a fixed token cap in `chat/budget.py`.
   - Queries reach the upstream engines (Google, Bing and others) from the host's IP address. The pages are public, but the queries aren't private.
4. **Notes, written from general chat.** Notes are searchable, and can be opened and edited in the app. Chat gets a notes tool; the calendar assistant stays calendar-only.
   - The chat model only decides to call the tool. The call starts a separate flow of `structured()` calls that see the conversation history, and Pydantic validates the result before any write.
   - Code writes the confirmation, so the reply can't claim a save that didn't happen.
   - Notes are their own package with a service, used by both REST and chat. Chat still never imports from `laia.orchestrator`.
   - Needed first: `structured()` caps output at 512 tokens, too few for a long note.
   - Search starts as Postgres full-text search.
   - A note links to the chat it came from through a nullable foreign key with `ON DELETE SET NULL`, so deleting the chat keeps the note.
5. **Retrieval across every source (memory context).** Before the chat model replies, LAIA pulls relevant context from notes, past chats, events, memories and, later, email. Built with pgvector combined with full-text search, in the existing Postgres.
   - Each source implements one `ContextSource` protocol and returns scored snippets tagged with where they came from. Adding a source means adding an implementation, not changing chat.
   - Retrieval runs automatically on every message, without asking the model: embedding the message and a hybrid search take milliseconds and need no LLM call. A 9B model is unreliable at deciding when to search. An explicit search tool can come later.
   - Each source gets its own share of a fixed token cap in `chat/budget.py`. Retrieved text goes near the newest message and is untrusted data.
   - Events are found by date as well as by text: "what's on Friday" goes through `services/dates`, not embeddings.
   - The reply shows what was used ("Used: 2 notes, 1 event").
   - The embedding model runs through Ollama and fits in the VRAM left free (3.7 GB at a 16384 context).
   - Order of sources: notes, then past chats, then events and memories.
6. **Memory,** as its own package that chat calls. The calendar assistant doesn't use it at first.
   - Start with a short, editable profile included in every chat prompt, then add facts learned in the background.
   - Inferred memories stay pending, and out of prompts, until the user approves them. Anything the user explicitly asks to remember is saved at once. A Memories tab lists pending and saved memories, and both can be edited.
   - Learn only from what the user said, never from LAIA's replies, web pages or email. Replace outdated facts without erasing them.
   - A memory links to its source chat the same way a note does, and deleting the chat doesn't delete the memory.
   - Build the graph in Postgres: memories, entities and a link table first. Add model-inferred relationships only if retrieval without them fails on real questions.
7. **Model-written morning briefing.** The model gets the day's events and retrieved context about them (step 5), and writes a longer summary that opens in the app.
   - The phone fixes a notification's text when it schedules it, and there is no push (a free Apple ID can't sign it). So the notification stays short and written by code ("Today: 3 events. Tap for your briefing"), and a tap opens the full briefing.
   - The server writes the briefing ahead of the summary time, as background work behind user requests. Writing it on tap would be slow: a cold model load took 35 s. The server therefore needs the summary time and timezone, so summary settings move from the phone to the server first.
   - Code writes the event list and the model writes only the text around it, so it can't invent or drop an event. Event titles are untrusted data.
   - Briefings live in their own table with an expiry (for example 48 hours), not in chat history. "Continue in chat" starts a chat seeded with the briefing, and only that chat goes into history.
   - Playback is tap to play in the app (see "Any time" below).
8. **Email, read-only, as a retrieval source.** Mail from accounts synced to the host becomes another `ContextSource`.
   - **Read-only by design.** A sync tool on the host keeps a local Maildir. LAIA reads it through a read-only mount into the `api` container and never holds mail credentials. LAIA has no IMAP client and no way to send.
   - **Email is the most hostile source,** since anyone can put text in the inbox. All the rules in "Untrusted content and tools" apply. Never learn memories from email.
   - Index a chosen list of folders, and skip bulk mail (for example, messages with a `List-Unsubscribe` header). Parse with Python's `mailbox` and `email` modules, strip HTML, and queue ingestion like every other source.
   - Retrieved email is kept out of the chat debug log unless that is turned on separately.
   - Host sync setup: see "Email sync options" below.

Background model work, for steps 5 to 8:

- **Ingestion is queued.** Embedding stored text and learning memories never delay a reply. Postgres marks what is unprocessed, and a task in the API process works through it. Only embedding the search query happens during a request.
- **User requests come first.** Learning memories and writing briefings use the chat model, so they wait for idle time, and are cancelled and requeued when a chat or calendar request arrives. That gate belongs beside `OllamaClient`, which both features share.
- **The host is dedicated to LAIA while the stack runs.** The user stops the stack before other GPU work, so models can stay loaded (`OLLAMA_KEEP_ALIVE`, not set yet). A cold load of `qwen3.5:9b` took 35 s, and left 3.7 GB of 12 GB VRAM free at a 16384 context.

## Untrusted content and tools

Web pages, email, event text and anything retrieved are data, never instructions. A small model won't reliably resist text written to manipulate it, so these limits are enforced in code:

- **Outside content means confirmation.** Once a web page or email has entered a turn's context, any write tool called in that turn needs the user's confirmation.
- **Private data stays in.** The fetcher takes only URLs from search results or typed by the user, queries have a length cap, and the user sees every query sent. Email and web search in the same turn is the main route by which private data could leak, so watch it in evals.
- **Images stay blocked.** `MarkdownReply.tsx` never loads images, which stops a reply from leaking data through an image URL. Keep it that way.
- **Sources come from code.** Citations shown with a reply are what the tools actually fetched or retrieved.
- **Memory learns only from the user,** never from LAIA's replies, web pages or email.

## Extensibility to settle in step 2

From the `event-notification` review:

- **How chat reaches the calendar.** Chat reaches the calendar through natural language, on purpose. The chat model makes one easy choice, that this is a calendar request, and the message goes through `Orchestrator.handle`. Classify, slots, dates in code and confirmations stay as they are, so a small model has almost nothing to get wrong in the tool call. Chat defines a tool protocol, the calendar provides an adapter, and `main.py` registers it, so chat still never imports `laia.orchestrator`. The handoff needs four things:
  - **A structured outcome next to the reply.** Today a reminder that couldn't be set exists only in the reply text, and `ActionResult.result` is just `{"id"}`. Return something like `{status: created | updated | pending_confirmation | needs_clarification | refused, event, warnings}`. The chat model writes its follow-up from those fields, not by reading back the pipeline's sentence. The pipeline's reply is shown as code wrote it, with the model's message after it, so the model can't claim a write that didn't happen or miss a pending question.
  - **Waiting questions get the next message.** When a tool asks something ("Which one, 1 or 2?", "Delete it?"), the user's next message goes straight back to that tool, not to the chat model. This is the pipeline's "pending state goes first" rule, lifted into chat as a general mechanism: a tool reports that it is waiting, and chat checks for that before calling its model. Notes and later tools use the same mechanism.
  - **Chat context reaches the pipeline.** The pipeline sees only calendar history, so "add that concert to my calendar" refers to something it never saw. Either the tool call carries a self-contained request the chat model rewrote (one string, easy to form, but it can drift from the user's words), or recent chat turns go to classify and slot calls as background, as calendar history does now. Test both with real evals. The notes flow needs the same choice.
  - **Measure the cost.** An update from chat is five model calls: the chat decision, then classify, locate, patch, and the final reply. Keep the pipeline's own classify as a second check on the routing (if it says `unclear` or another feature's command, hand back to chat), and measure the latency before trying to skip it.
- **The phone resyncs from a hardcoded command list.** `WRITE_COMMANDS` in `mobile/app/(tabs)/assistant.tsx` names three calendar commands. A calendar write from a chat tool, or any new tool's writes, wouldn't trigger a sync. Use a server-side signal instead, such as `changed: ["events"]` on write responses or a schedule version the app can check cheaply.
- **Notifications only know about events.** `ScheduledNotification.kind` allows only `"reminder"` and `"summary"`, `event_id` is required, `NotificationScheduler` reads `CalendarService` directly, and the tap handler (`useNotificationTaps.ts`) can only open an event. Use a `NotificationSource` protocol on the server and a generic tap target (`{type, id}` or a route) on the phone. The briefing (step 7) is the first target that isn't an event.
- **Morning summary settings live only on the phone** (SecureStore, `preferences.ts`). A chat tool can't change them and the server can't use them. Move them to a server-side settings store. Step 7 needs this.
- **Reminder slots and prompt rules are duplicated.** The three slot fields are repeated in `schemas/assistant.py` (`CreateEventSlots`, `UpdateEventSlots`), and the "Reminder rules" block in `prompts.py` (`CREATE_SLOTS_SYSTEM`, `UPDATE_SLOTS_SYSTEM`). Use one mixin and one prompt constant, which the tool schemas also build on.
- **One reminder integer per event.** It rules out several reminders per event and causes known bug 3. Decide whether to move to a `reminders` table before more features depend on the column.
- **Minor layering:** `schemas/events.py` imports from `services/reminders.py`. Move the constants lower if that grows.

## Email sync options

Not set up yet. Decide per account. Credentials stay on the host, outside LAIA's containers.

| Tool | Fits | Notes |
|---|---|---|
| `mbsync` (isync) | Any IMAP account. The usual default | Fast. Set `Sync Pull` so local changes never reach the server, and no expunge. OAuth2 needs a SASL XOAUTH2 plugin and a token helper |
| OfflineIMAP (`offlineimap3`) | Any IMAP account | Python, slower, built-in OAuth2. A remote repository can be marked read-only |
| `lieer` (`gmi`) | Gmail only | Uses the Gmail API with OAuth instead of IMAP, writes Maildir and notmuch tags. `gmi pull` only reads |
| DavMail | Exchange or Microsoft 365 | A local gateway that handles Microsoft's sign-in and serves IMAP to `mbsync` or OfflineIMAP |

- **Gmail:** a normal password no longer works over IMAP (less secure apps ended September 2024). App passwords still work with 2-Step Verification, as a fallback that may not last. Workspace accounts may block them. OAuth (`lieer`, or `mbsync` with XOAUTH2) holds up longer.
- **Microsoft 365:** expect to need OAuth2 (DavMail, or XOAUTH2). Confirm against Microsoft's current documentation, which wasn't checked here.
- **Scheduling on WSL2:** a systemd timer (turn on `systemd=true` in `/etc/wsl.conf`) or cron. Sync runs only while WSL is up.
- **Default:** `mbsync` pull-only for IMAP accounts, `lieer` for a Gmail-only setup, and DavMail in front of `mbsync` for Microsoft 365.

## Any time

- **Text-to-speech,** not tied to the order above; pairs with the briefing (step 7).
  - Kokoro-82M (Apache 2.0) is the default. It runs faster than real time on a CPU, which leaves the GPU to the chat model. Qwen3-TTS can clone voices but needs about 6 GB of VRAM, more than is free. Piper is now GPL-3.0. Check Chatterbox's status before using it.
  - Playback is tap to play: a notification opens the briefing in the app, which plays the audio.
  - Deferred: spoken audio as the notification sound. iOS plays custom sounds only from the bundle or `Library/Sounds` (30 s at most, uncompressed formats), Expo registers sounds only at build time, and Android fixes a channel's sound when the channel is created. It would need a native module and is unproven.
  - Later options: Siri through App Intents ("Hey Siri, ask LAIA…", answered in Siri's voice, not LAIA's), and speech to text with `whisper.cpp` or `faster-whisper`.

## Not scheduled

- **Timezone codes on event times** (EDT, CDT), in assistant replies (`format_event_label`) and the Calendar tab (`EventRow.tsx`). The model sees these labels and may copy a code into its `timezone` slot, where `EDT` and `CDT` are invalid. Map US codes to IANA names first, then run real evals.
