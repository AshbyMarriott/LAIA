# LAIA Mobile

Expo (React Native) client for the self-hosted LAIA assistant. The phone is a thin client: natural language and calendar reads go to your host API over Tailscale or WireGuard.

## Features

- **Setup** — host URL + API key, with connection test (`/healthz` + `/api/health/ollama`)
- **Chat** — general conversation with the local model (`POST /api/chat`). A **Think** switch asks the model to reason before replying (slower). Replies are shown as Markdown; images in them are never loaded. A reply cut off at the length limit gets a **Continue** button. Each reply can be copied, and **View reasoning** shows what the model thought first, as plain text. **New chat** starts a fresh conversation; the last one reopens when the app starts. **History** lists past chats from the server, newest first: tap one to continue it, or delete it.
- **Assistant** — calendar requests in plain language (`POST /api/assistant/chat`) with `conversation_id`, cancelable long requests
- **Pending UI** — confirmation (Yes/No), disambiguation (numbered choices), slot clarification
- **Calendar** — event list and search via `GET /api/events`. Tap an event to change its reminder or delete it (after a confirmation).
- **Notifications** — event reminders and a morning summary, scheduled on the phone as local notifications. There is no push service. Tapping a reminder opens its event; tapping a summary opens the day's first event.
- **Settings** — update or clear credentials (secure storage on device), and turn the morning summary on or off and set its time

## Prerequisites

1. LAIA API running and reachable on your Tailscale/WireGuard network
2. Phone and host on the same tailnet (for a physical device)
3. Node.js 22.13+ and npm
4. Xcode on a Mac for iPhone, or the Android SDK for Android

> The Compose stack may bind the API to `127.0.0.1:8000` on the host. From another device you typically need to publish/bind the API on the Tailscale interface (or use Tailscale Serve / a reverse proxy).
>
> Point the app at whatever URL actually answers `/healthz` from the phone or simulator.
>
> **iOS Simulator:** `http://127.0.0.1:8000` works only if the API runs on the same Mac. For a remote LAIA host, use its Tailscale IP/hostname.

## Build and install

The app has its own native build because replies in **Chat** are rendered as Markdown by a native library. **It doesn't run in Expo Go.** `expo run` generates the `ios/` and `android/` folders, which are gitignored; change `app.json` instead of editing them.

```bash
cd mobile
npm ci
```

### iPhone (needs a Mac with Xcode)

Connect the iPhone by cable, turn on Developer Mode on it, and sign in to Xcode with your Apple ID. Then:

```bash
npm run ios:release   # asks which device, then builds and installs
```

- **Signing:** a free Apple ID works, but the app stops opening after 7 days until you build it again. A paid developer account lasts a year.
- **Bundle identifier:** if Xcode says `local.laia.mobile` isn't available, set your own `ios.bundleIdentifier` in `app.json`.

### Android (needs the Android SDK and a JDK)

Connect a phone with USB debugging on, or start an emulator. Then:

```bash
npm run android:release
```

The APK is signed with the template's public debug key. That's fine for your own phone, but use your own keystore before giving the app to anyone else.

A release build contains its JavaScript, so it runs without the dev server. Run the command again to update the app.

## Develop

A debug build reloads as you edit, and needs the dev server running:

```bash
npm run ios       # debug build, then starts the dev server
npm run android
npm start         # dev server only, once a debug build is installed
npm run web
```

Rebuild after changing native dependencies or `app.json`. If the native folders are out of date, regenerate them with `npx expo prebuild --clean`.

## Plain HTTP

The API is served over plain HTTP, and the VPN encrypts it. Standalone builds block plain HTTP unless `app.json` allows it:

- **iOS** allows Tailscale addresses (`100.64.0.0/10`), `*.ts.net` names, private network ranges and `.local` names. For any other host, add it to `NSExceptionDomains` or use HTTPS. Address ranges need iOS 17 or later.
- **Android** has no setting for address ranges, so plain HTTP is allowed to every host (`usesCleartextTraffic`). Only enter a plain `http://` URL for a host on your VPN or local network.

## Configure in the app

| Field | Value |
|-------|--------|
| Host URL | e.g. `http://100.x.y.z:8000` (Tailscale IP) or your MagicDNS name |
| API key | same as `LAIA_API_KEY` on the host |

Credentials are stored with **expo-secure-store** on iOS/Android (Keychain/Keystore). On web they use `localStorage` (less secure; fine for local dev only).

## Project layout

```text
app/                 Expo Router screens (setup, chat, assistant, calendar, settings)
src/features/chat/   General chat: screen, history (app/chat-history.tsx), reply actions, Markdown replies,
                     on-device cache and API types (app/(tabs)/chat.tsx only routes to it)
src/features/reminders/  Notifications: sync, event screen (app/event/[id].tsx), summary settings
src/api/             Typed HTTP client + error helpers
src/storage/         Secure settings persistence
src/context/         Settings + client provider
src/components/      Chat bubbles, pending actions, event rows
src/theme/           Colors
```

## Notes

- Do **not** put Ollama on the public internet; the phone never talks to Ollama directly.
- Chat latency of several seconds is expected while the local model runs.
- Destructive deletes still require server-side confirmation; the Yes/No buttons send `yes` / `no` as chat messages.
- Voice (STT/TTS) is intentionally out of scope for this client version.
- **Notifications are synced, not pushed.** The server works out what to schedule (`GET /api/notifications/schedule`); the app replaces its scheduled notifications with that list. It syncs when it opens or returns to the foreground, when the Calendar tab loads, after any change made in the app (including through the Assistant), and when the summary settings change. Changes made through REST, Postman or the CLI reach the phone at its next sync. If the phone can't reach the API, what is already scheduled stays.
- **A notification's text is fixed when it is scheduled,** so an event changed elsewhere shows its old time until the next sync.
- **iOS keeps at most 64 pending notifications per app.** The app schedules the nearest 60 and tops up at each sync. Anything more than 30 days ahead waits for a later sync, so open the app now and then.
- **A free Apple ID is enough.** Local notifications don't need the push entitlement, so `app.json` sets `enableRemoteNotifications: false` on the `expo-notifications` plugin. Without it the plugin adds `aps-environment`, which a free Apple ID can't sign.
- **Android may deliver a few minutes late.** The app doesn't ask for exact-alarm permission, so Android can batch notifications to save battery.
- **Adding notifications needed a native rebuild** (`expo-notifications` and `@react-native-community/datetimepicker`).
- **Chat history needed one too** (`expo-clipboard` and `expo-file-system`). Run `npm ci` and rebuild after pulling it.
- **Chats are kept on the server until you delete them.** The phone saves copies of the list and the 30 most recent chats in its app storage (`chat/` under the document directory), so they open at once and can be read offline. Copies refresh whenever the server answers and are removed when a chat is deleted. Pointing the app at a different host clears them. The web build keeps no copies.
