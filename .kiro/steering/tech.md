---
inclusion: always
---
# Tech stack and constraints

- Backend: Python 3.11, FastAPI, uvicorn, native WebSockets. One process. No database server:
  in-memory state plus a JSON snapshot file (`data/state.json`) and audio files in `data/clips/`.
- Frontend: plain HTML/CSS/JavaScript ES modules in `web/`, no build step. Leaflet 1.9 from a CDN for the map,
  OpenStreetMap tiles with attribution. Installable PWA (manifest + service worker for the app shell only).
- Audio: browser MediaRecorder (webm/opus on Android/desktop, mp4/aac on iOS Safari). Max clip 20 s.
  All sound effects (squelch, static, roger beep) are synthesized with the Web Audio API. No audio files from
  third parties, no copyrighted music.
- AI ("Spirit Box"): Google Gemini via Vertex AI REST `generateContent` with the audio inline, asking for strict
  JSON. Credentials come only from the environment (`GOOGLE_APPLICATION_CREDENTIALS`, `GCP_PROJECT`,
  `GCP_LOCATION`, `GEMINI_MODEL`). Never write a key or token into the repository.
  When credentials are missing the server must still work and use a deterministic offline stub so tests run.
- Performance budget: server idle CPU < 1 %, < 150 MB RAM; page JS < 60 KB of our own code; first load < 1 s on
  4G after the CDN cache. A voice clip must reach other riders in under 3 seconds on the same network.
- Tests: pytest + hypothesis (property-based tests) for the pure logic (hazard TTL, pin merging, channel
  routing, clip validation). Run `.venv/Scripts/python -m pytest -q` (Windows dev box; the venv already has the requirements) before saying a task is done.
