# Ghost Rider CB

A resurrection of the 1970s–90s CB radio for today's night-shift gig delivery riders.
Push to talk. No sign-up. Ghost hazard pins on a map that fade when the danger is gone.

---

## Who it is for

Food and parcel delivery riders working at night on motorbikes and e-bikes.
They ride with gloves and a helmet, cannot safely read a screen while moving,
and are alone on dark roads.  Many are migrants who do not share a language.

The app lets a rider say "black ice on the bridge" once — and everyone on the
channel hears it, sees it on the map, and receives a translated version in
their own language.

---

## What it does

1. **Push to talk** — one giant button (or a headset media button) records a
   short voice clip (up to 20 s) and broadcasts it to everyone on the channel.
   Incoming clips auto-play, walkie-talkie style.  No typing, ever.

2. **Spirit Box (AI)** — the server sends every clip to Gemini via Vertex AI.
   The AI returns a transcript, detects the language, translates it for every
   rider on the channel, and — if the clip describes a road hazard — returns
   a structured hazard record (type, severity, one-line summary).

3. **Ghost pins** — hazard pins appear on the map at the sender's location.
   They fade as they age and disappear when their lifetime expires (black ice
   lasts 3 h, a police checkpoint 45 min).  Riders can say "cleared" to remove
   a pin early.  Pins within 150 m of the same type merge instead of stacking.

---

## Running locally

### Prerequisites

- Python 3.11+ with the project virtual environment activated.
- A modern browser (Chrome/Edge/Firefox on Android or desktop; Safari iOS works for playback).
- Microphone permission granted in the browser.

### Install dependencies

```bash
# From the repository root
pip install -r requirements.txt
```

### Start the server

```bash
uvicorn server.app:app --reload --host 0.0.0.0 --port 8000
```

Then open `http://localhost:8000` (or `http://<your-lan-ip>:8000` from a phone
on the same Wi-Fi).

### Run the demo bot

The demo bot spins up simulated riders who upload pre-recorded WAV clips along
a short circular route.  This lets one person see the full flow — PTT
broadcasts, Spirit Box readings, ghost pins — without real riders.

```bash
python scripts/ghost_riders.py \
    --base-url http://localhost:8000 \
    --channel 13 \
    --center 51.5074,-0.1278 \
    --interval 8 \
    --riders 3
```

If no WAV files exist in `demo/clips/` the script generates synthetic sine-tone
clips automatically.

| Flag | Default | Meaning |
|------|---------|---------|
| `--base-url` | `http://localhost:8000` | Server root URL |
| `--channel` | `13` | Channel number to join |
| `--center` | `51.5074,-0.1278` | Lat,lon of the route centre |
| `--interval` | `8` | Seconds between uploads per rider |
| `--clips-dir` | `demo/clips` | Directory of `*.wav` demo clips |
| `--riders` | `3` | Number of simulated riders (1–6) |
| `--verbose` | off | Enable DEBUG logging |

---

## Environment variables

Set these before starting the server to enable live Gemini AI.
**Never write credentials into files or commit them to version control.**

| Variable | Purpose |
|----------|---------|
| `GOOGLE_APPLICATION_CREDENTIALS` | Path to a GCP service-account JSON key file |
| `GCP_PROJECT` | Google Cloud project ID that owns the Vertex AI quota |
| `GCP_LOCATION` | Vertex AI region, e.g. `us-central1` (default: `global`) |
| `GEMINI_MODEL` | Gemini model name (default: `gemini-2.5-flash-preview-04-17`) |
| `GEMINI_THINKING` | Thinking budget: `LOW` (default), `OFF`, or `MEDIUM` |
| `SPIRIT_STUB_SCRIPT` | Path to a JSON file mapping clip ids to canned readings (demo/tests) |

When `GCP_PROJECT` or `GOOGLE_APPLICATION_CREDENTIALS` is absent the server
starts normally and uses an offline stub — transcripts read "(offline)" and no
ghost pins are created.  All tests run in this mode.

---

## Running tests

```bash
.venv/Scripts/python -m pytest -q
```

The test suite includes property-based tests (Hypothesis) for the ghost engine
and channel hub, example tests for clip validation, and integration tests
for the FastAPI endpoints.  Tests run without any cloud credentials.

---

## Project layout

```
server/
  app.py          FastAPI routes + WebSocket hub
  hub.py          Channel membership (pure, property-tested)
  ghosts.py       Hazard pins: create, merge, expire, opacity (pure, property-tested)
  spirit_box.py   Gemini / Vertex AI call + offline stub
  store.py        Audio clip store + 24 h purge + ghost snapshot
web/
  index.html      Single-page app shell
  app.js          WebSocket client, recorder, playback queue
  radio.js        Web Audio squelch / static / roger beep (synthesized)
  map.js          Leaflet map, ghost markers, proximity warnings
  style.css       Dark CRT radio theme
  manifest.webmanifest  PWA manifest
  sw.js           Service worker — app-shell cache + network-first HTML
  icons/          Generated PNG + SVG icons (no third-party art)
scripts/
  ghost_riders.py Demo bot: simulated riders on a route
  gen_icons.py    Icon generator (stdlib only, no Pillow)
tests/            pytest + hypothesis
demo/clips/       Synthetic WAV clips (auto-generated on first demo run)
data/             Runtime state — git-ignored
```

---

## How Kiro was used

Ghost Rider CB was built entirely inside **Kiro IDE** using its agentic spec,
steering, and hook system.

### Specs
A three-document spec (`requirements.md`, `design.md`, `tasks.md`) was written
up front in `.kiro/specs/ghost-rider-cb/`.  Kiro's spec panel showed task
completion status and the agent referenced the spec at the start of every
coding session to stay on track.

### Steering files
Three always-included steering files in `.kiro/steering/` kept every agent
invocation grounded in product context, repository layout, and stack
constraints — no need to repeat "use FastAPI, no database, no build step" in
every prompt.

### Hooks
Three hooks in `.kiro/hooks/` ran automatically on file saves:
- **`guard-secrets`** — scanned every file for credential patterns and
  interrupted the session if anything resembling a key was about to be written.
- **`run-property-tests`** — re-ran the Hypothesis test suites for `ghosts.py`
  and `hub.py` after any edit to those modules.
- **`a11y-contrast-check`** — warned when new CSS colour values risked falling
  below the 7:1 contrast target.

### Custom agent
The `ghost-builder` agent profile in `.kiro/agents/ghost-builder.json` loaded
the spec, design doc, and all three steering files into context automatically,
so individual task prompts stayed short.

### Property-based tests
Hypothesis drove the correctness story for the two pure modules:
- `test_ghosts.py` verifies that merging never yields two live pins of the same
  type within 150 m, that opacity stays in [0, 1] and is non-increasing, and
  that clear rules enforce the right thresholds.
- `test_hub.py` verifies that a sender never receives their own broadcast and
  that every other rider on the channel does.

### Live-eval bug fixes
Running the app against two real phones on a local Wi-Fi network revealed
several issues caught during live evaluation:

- **Vertex AI schema validation** — the original response schema used a nested
  nullable hazard object.  Vertex AI rejected it.  The schema was flattened to
  top-level `hazard_type`/`hazard_severity`/`hazard_summary`/`hazard_cleared`
  fields with `hazard_type="none"` as the explicit no-hazard sentinel.
- **Thinking budget** — `thinkingBudget: "MINIMAL"` returned HTTP 400 from the
  Gemini 2.5 Flash API; changed to `thinkingLevel: "LOW"`.
- **iOS Safari MIME** — `audio/mp4` was not in the original allowed-MIME set;
  added so iOS clips pass server validation.
- **Global Vertex endpoint** — the `global` location requires the host
  `aiplatform.googleapis.com` (no region prefix); a conditional in
  `_endpoint_url()` handles this.
