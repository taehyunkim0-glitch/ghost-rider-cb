# Implementation Plan — Ghost Rider CB

- [x] 1. Project skeleton
  - Create `server/`, `web/`, `tests/`, `requirements.txt` (fastapi, uvicorn[standard], python-multipart, httpx,
    google-auth, pytest, hypothesis), `.gitignore` (data/, __pycache__, .venv, .env — but NOT .kiro), MIT `LICENSE`.
  - _Requirements: 7_
- [x] 2. Ghost engine (`server/ghosts.py`) with property-based tests
  - Lifetimes, haversine, merge within 150 m, clear rules (2 clears when confirmations ≥ 3), expire, opacity.
  - Write hypothesis tests first in `tests/test_ghosts.py`.
  - _Requirements: 5.2, 5.3, 5.4_
- [x] 3. Channel hub (`server/hub.py`) with property-based tests
  - join/leave/targets/languages; sender exclusion property.
  - _Requirements: 1.2, 3.2_
- [x] 4. Spirit Box (`server/spirit_box.py`)
  - Vertex AI REST call with JSON response schema, hedged request (GEMINI_HEDGE_AFTER 6 s, GEMINI_TOTAL_TIMEOUT 20 s),
    offline stub, `SPIRIT_STUB_SCRIPT` support.
  - Example tests with the stub and the hedge; one guarded live test that is skipped without credentials.
  - _Requirements: 4_
- [x] 5. Store and API (`server/store.py`, `server/app.py`)
  - POST `/api/clips` (multipart: audio, channel, rider_id, lat, lon, duration_ms) with validation;
    GET `/clips/{id}`; WebSocket `/ws?channel=&handle=&lang=`; background reading task; ghost events;
    periodic expiry and 24 h purge; serve `web/` at `/`.
  - _Requirements: 2.3, 2.4, 4.1, 4.3, 5.1, 7.2, 7.3_
- [x] 6. Radio face UI (`web/index.html`, `style.css`, `radio.js`)
  - Dark CRT radio, giant PTT button, channel dial, listener count, signal LED, last transcript, synthesized sounds.
  - _Requirements: 2.1, 2.2, 6_
- [x] 7. Client logic (`web/app.js`)
  - Onboarding (handle, language), WebSocket with backoff, MediaRecorder hold/tap modes, 20 s cap, upload,
    playback queue with squelch, never play own clip, headset media button via Media Session API.
  - _Requirements: 1, 2, 3_
- [x] 8. Map and ghosts (`web/map.js`)
  - Leaflet map drawer, SVG ghost markers, fading opacity, proximity warning with speech synthesis once per ghost.
  - _Requirements: 5.1, 5.2, 5.5_
- [x] 9. PWA shell (`manifest.webmanifest`, `sw.js`, icons)
  - _Requirements: 6_
- [x] 10. Demo mode
  - `scripts/ghost_riders.py`: simulated riders that send pre-recorded synthetic clips along a route so a single
    person can demo the channel. README with run instructions.
  - _Requirements: all (demo)_
- [x] 11. Bug fixes: translation coverage + map PTT occlusion
  - **Bug 1 (Req 4.1):** `_enrich_clip` in `server/app.py` was subtracting `{"en"}` from the channel languages
    before calling the Spirit Box, so English-speaking riders received the raw (untranslated) transcript instead
    of an English translation. Fix: pass the full `hub.languages(channel)` set (no subtraction). Regression test:
    a channel with one `ko` rider and one `en` rider must have `"en"` in the target languages passed to the
    Spirit Box.
  - **Bug 2 (Req 6.4):** while the map drawer is open the giant PTT button floated over the centre of the map,
    hiding the rider marker and nearby ghost pins. Fix: when `map-open` class is present on `#app`, CSS docks
    the PTT to the bottom-right corner as a 64 × 64 px button (touch target ≥ 64 px maintained). Full-size
    centred PTT is restored when the drawer closes. `toggleMapDrawer` in `app.js` toggles the `map-open` class.
  - **Bug 2 regression fix (Req 6.4):** the first CSS fix placed `#ptt-wrap` at `z-index: 25` (fixed corner)
    but left `#radio-face` with `flex: 1` and `z-index: var(--z-ui)` (30). Once `#ptt-wrap` was pulled from
    the flex flow, `#radio-face` expanded to fill the full viewport and its z-index 30 painted over both the
    open map drawer (z-index 20) and the docked PTT (z-index 25), making them invisible on a 390×844 phone.
    Fix: added `.map-open #radio-face { flex: none; flex-shrink: 1; z-index: 1; }` so the radio face can no
    longer expand or cover the map/PTT when the drawer is open. Four CSS regression tests added to
    `tests/test_pwa.py`: stacking order, flex growth prevention, PTT z-index above drawer, PTT position:fixed.
  - Write tests first (server: regression for Bug 1 in `tests/test_app.py`).
  - Run `.venv/Scripts/python -m pytest -q` to confirm all tests pass.
  - _Requirements: 4.1, 6.4_
