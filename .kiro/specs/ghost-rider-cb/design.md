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
  response schema. Requests are hedged: the first request is sent with a per-request timeout equal to the total
  budget; if it has not answered within `GEMINI_HEDGE_AFTER` seconds (default 6) one identical second request is
  sent in parallel and the first response wins, the loser is cancelled. If nothing answers within
  `GEMINI_TOTAL_TIMEOUT` seconds (default 20) the reading is the silent fallback ("the spirits are silent").
  Offline stub: returns transcript "(offline)" and no hazard, unless the environment variable
  `SPIRIT_STUB_SCRIPT` points to a JSON file mapping clip ids to canned readings (used in demos
  and tests).
  **Translation target languages:** `_enrich_clip` passes `hub.languages(channel)` (the full set, no
  subtraction) to the Spirit Box so English-speaking riders receive a translated reading just like any other
  language. The client's `showReading` already prefers `translations[myLang]` over the raw transcript, so a
  translation for the clip's own detected language is simply redundant but harmless.
- **store.py** — writes clips to `data/clips/<id>.<ext>`, keeps metadata in memory, snapshots ghosts every 30 s,
  purges clips older than 24 h every 10 min.
- **web/** — `app.js` state machine: `idle → recording → sending → idle`, playback queue, reconnect;
  `radio.js` synthesizes squelch (band-passed noise burst), static bed, roger beep (two short sine tones);
  `map.js` renders ghosts as SVG ghost markers whose opacity follows `opacity` sent by the server.

## Map-open PTT layout
When the map drawer is open, `#app` gains the CSS class `map-open`.  Style rules scoped to `.map-open #ptt-wrap`
dock the PTT button to the bottom-right corner of the screen as a compact 64 × 64 px circle that sits above the
map (z-index above `--z-drawer`).  Closing the drawer removes the class and restores the full-size centred PTT.
This avoids the PTT disc hiding the rider marker and nearby ghost pins which are typically centred on the map.

A second rule, `.map-open #radio-face { flex: none; flex-shrink: 1; z-index: 1; }`, is also required.
Without it, pulling `#ptt-wrap` out of the flex flow lets `#radio-face` (which has `flex: 1` in the default
layout) expand to fill the entire viewport, and its `z-index: var(--z-ui)` (30) would then paint over both the
open map drawer (z-index 20) and the docked PTT (z-index 25), making them invisible.  Setting `flex: none` stops
the section from expanding; setting `z-index: 1` ensures its stacking context is below the drawer and PTT.

## Data model
- Clip: `id, channel, rider_id, handle, mime, duration_ms, lat?, lon?, created_at`
- SpiritReading: `clip_id, transcript, lang, translations{lang: text}, hazard?{type, severity, summary, cleared}, silent`
- Ghost: `id, type, severity, summary, lat, lon, created_at, expires_at, confirmations, clears`

## WebSocket events (server → client)
`hello{rider_id, listeners}`, `presence{listeners}`, `clip{clip, url}`, `reading{...}`,
`ghost{ghost}`, `ghost_gone{id}`, `ghosts{list}` (on join).

## Error handling
- Upload validation (size, duration, mime) returns 400 with a reason.
- AI failure never blocks delivery; it becomes `reading{silent: true}`. The Spirit Box hedges: first request, a
  second identical request after `GEMINI_HEDGE_AFTER` (default 6 s), winner-takes-all, both cancelled at
  `GEMINI_TOTAL_TIMEOUT` (default 20 s) with the silent reading returned. The per-request HTTP timeout is the
  remaining total budget so a straggler can never outlive the budget.
- WebSocket send failures drop that rider from the hub.

## Testing strategy
- Property-based tests (hypothesis) for `ghosts.py`: merging never yields two live ghosts of the same type within
  150 m; expiry is monotonic; opacity is in [0, 1] and non-increasing over time; clear rules.
- Property tests for `hub.py`: a sender never receives their own clip; every other rider on the channel does.
- Example tests for upload validation and the offline Spirit Box.
- Example tests for the hedged request: a slow first call with a fast second call (second wins, loser cancelled),
  a fast-failing first call (hedge starts immediately), a first call answered inside the hedge window (no second
  call), and both calls hanging (silent fallback at the total timeout).
- Manual end-to-end: two phones on the same Wi-Fi, measure clip latency.
