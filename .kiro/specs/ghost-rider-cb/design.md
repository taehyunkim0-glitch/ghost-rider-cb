# Design — Ghost Rider CB

## Overview
One FastAPI process serves the static PWA, a REST endpoint for clip upload, and a WebSocket per rider.
Delivery and enrichment are split: upload → immediate broadcast of `clip` event → background task calls the
Spirit Box → broadcast `reading` event → ghost engine may emit `ghost` events.

```
rider A ──POST /api/clips──▶ app.py ──ws "clip"──▶ riders B, C   (target < 3 s)
                               │
                               └─ asyncio task ─▶ spirit_box.read(audio, langs) ─▶ ws "reading"
                                                         │
                                                         └─▶ ghosts.report(hazard, loc) ─▶ ws "ghost"/"ghost_gone"
```

## Components
- **hub.py** — `Hub` keeps `channel -> {rider_id: Rider(handle, lang)}`. Pure methods: `join`, `leave`,
  `targets(channel, exclude)`, `languages(channel)`. Socket sending lives in app.py so the hub is testable.
- **ghosts.py** — `GhostBook` with `report(type, severity, summary, lat, lon, now) -> (ghost, "created"|"merged")`,
  `clear(lat, lon, now)`, `expire(now) -> [gone]`, `opacity(ghost, now)`. Distance by haversine.
  Lifetimes from Requirement 5.2. Merge radius 150 m, warn radius 300 m (client side).
- **spirit_box.py** — `async read(audio_bytes, mime, target_langs) -> SpiritReading`. Vertex AI REST
  `models/{GEMINI_MODEL}:generateContent` with inline audio and `responseMimeType: application/json` plus a
  response schema. Timeout 8 s. Offline stub: returns transcript "(offline)" and no hazard, unless the
  environment variable `SPIRIT_STUB_SCRIPT` points to a JSON file mapping clip ids to canned readings (used in demos
  and tests).
- **store.py** — writes clips to `data/clips/<id>.<ext>`, keeps metadata in memory, snapshots ghosts every 30 s,
  purges clips older than 24 h every 10 min.
- **web/** — `app.js` state machine: `idle → recording → sending → idle`, playback queue, reconnect;
  `radio.js` synthesizes squelch (band-passed noise burst), static bed, roger beep (two short sine tones);
  `map.js` renders ghosts as SVG ghost markers whose opacity follows `opacity` sent by the server.

## Data model
- Clip: `id, channel, rider_id, handle, mime, duration_ms, lat?, lon?, created_at`
- SpiritReading: `clip_id, transcript, lang, translations{lang: text}, hazard?{type, severity, summary, cleared}, silent`
- Ghost: `id, type, severity, summary, lat, lon, created_at, expires_at, confirmations, clears`

## WebSocket events (server → client)
`hello{rider_id, listeners}`, `presence{listeners}`, `clip{clip, url}`, `reading{...}`,
`ghost{ghost}`, `ghost_gone{id}`, `ghosts{list}` (on join).

## Error handling
- Upload validation (size, duration, mime) returns 400 with a reason.
- AI failure never blocks delivery; it becomes `reading{silent: true}`.
- WebSocket send failures drop that rider from the hub.

## Testing strategy
- Property-based tests (hypothesis) for `ghosts.py`: merging never yields two live ghosts of the same type within
  150 m; expiry is monotonic; opacity is in [0, 1] and non-increasing over time; clear rules.
- Property tests for `hub.py`: a sender never receives their own clip; every other rider on the channel does.
- Example tests for upload validation and the offline Spirit Box.
- Manual end-to-end: two phones on the same Wi-Fi, measure clip latency.
