# Requirements — Ghost Rider CB

## Introduction
Ghost Rider CB brings the CB radio back for night-shift delivery riders: push-to-talk voice channels, plus an AI
"Spirit Box" that turns what riders say into translated transcripts and fading hazard pins ("ghosts") on a map.

## Requirement 1 — Join a channel without an account
**User story:** As a rider, I want to start talking within seconds, so that I don't fiddle with sign-ups at night.
1. WHEN a rider opens the app for the first time THEN the system SHALL ask only for a handle (2–16 chars) and a
   preferred language, and SHALL remember both on the device.
2. WHEN a rider picks a channel (default "13 — Graveyard Shift") THEN the system SHALL connect over WebSocket and
   show how many riders are listening.
3. IF the connection drops THEN the system SHALL reconnect automatically with backoff (1 s, 2 s, 4 s … max 15 s)
   and show a "lost signal" state.

## Requirement 2 — Push to talk
**User story:** As a rider wearing gloves, I want one huge button, so that I can talk without looking.
1. WHILE the rider holds the talk button (or after one tap in "tap-to-toggle" mode) THE system SHALL record audio,
   and SHALL stop at 20 seconds at the latest.
2. WHEN recording stops THEN the system SHALL upload the clip and the sender's last known location and SHALL play a
   roger beep.
3. WHEN the server accepts a clip THEN it SHALL broadcast it to every other rider on the channel before any AI work.
4. IF a clip is shorter than 0.4 s or larger than 2 MB THEN the server SHALL reject it with a clear reason.
5. WHERE the device has a headset with a media button THE system SHALL let that button start and stop a
   transmission.

## Requirement 3 — Listen hands-free
1. WHEN a clip arrives THEN the system SHALL play a squelch, then the clip, without user action once audio has been
   unlocked by the first tap.
2. WHEN several clips arrive close together THEN the system SHALL queue them and play them in order, never
   overlapping, and SHALL never play the rider's own clip back.

## Requirement 4 — Spirit Box (AI transcript, translation, hazard detection)
1. WHEN a clip is accepted THEN the system SHALL send it to the AI and broadcast a reading containing: transcript,
   detected language, translations into the languages of the riders currently on the channel, and an optional hazard.
   The server SHALL request translations for ALL languages currently on the channel (not a subset), so that every
   rider — regardless of their language — receives a translation they can read. The client SHALL display
   `translations[myLang]` when present and fall back to the raw transcript when no translation for the rider's
   language is available.
2. The hazard SHALL be one of: ice, flood, closed_entrance, police_check, crash, road_work, dangerous_dog,
   other — with a severity 1–3 and a one-line summary.
3. The Spirit Box SHALL hedge its AI request: WHEN the first request has not produced a response within
   `GEMINI_HEDGE_AFTER` seconds (default 6) THEN the system SHALL send one identical second request in parallel,
   use whichever response arrives first, and cancel the other. IF neither request answers within
   `GEMINI_TOTAL_TIMEOUT` seconds (default 20) — or the AI is otherwise unavailable — THEN the clip SHALL still
   be delivered and the reading SHALL say "the spirits are silent".
4. The AI SHALL NOT invent hazards: a clip with no hazard SHALL produce no pin.

## Requirement 5 — Ghost pins
1. WHEN a reading contains a hazard and the sender shared a location THEN the system SHALL create a ghost pin there.
2. Each ghost SHALL expire after a type-based lifetime (ice 180 min, flood 120, closed_entrance 240,
   police_check 45, crash 60, road_work 480, dangerous_dog 60, other 60) and SHALL visibly fade as it ages.
3. IF a new hazard of the same type is reported within 150 m of a live ghost THEN the system SHALL merge it into that
   ghost (refresh its lifetime, increase its confirmation count) instead of creating a duplicate.
4. WHEN a rider says the hazard is gone ("cleared") near a ghost THEN the system SHALL remove it; two independent
   "cleared" reports are needed if the ghost has 3+ confirmations.
5. WHEN a rider comes within 300 m of a live ghost of severity ≥2 THEN the app SHALL speak a short warning
   (speech synthesis in the rider's language) once per ghost.

## Requirement 6 — Spooky, legible interface
1. The interface SHALL be dark, with contrast ≥ 7:1 for text, and touch targets ≥ 64 px.
2. The radio face SHALL show channel, listener count, signal state, and the last transmission's transcript.
3. All sounds SHALL be synthesized in the browser.
4. WHEN the map drawer is open the PTT button SHALL NOT obscure the rider's position or nearby ghost pins.
   While the drawer is open the PTT button SHALL be docked to a bottom corner of the screen at a reduced but
   still glove-friendly size (minimum touch target 64 × 64 px). The full-size PTT layout SHALL be restored
   when the drawer is closed.

## Requirement 7 — Privacy and retention
1. The system SHALL NOT require email, phone number, or login.
2. Clips and transcripts SHALL be deleted after 24 hours; ghosts disappear when they expire.
3. Locations SHALL be rounded to 4 decimal places (~11 m) before storage.
