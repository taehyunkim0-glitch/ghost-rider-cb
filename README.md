# Ghost Rider CB

A resurrection of the 1970s–90s CB radio for today's night-shift gig delivery riders.
Push to talk. No sign-up. Ghost hazard pins on a map that fade when the danger is gone.

**Try it live:** https://ghost-rider-cb-446993176148.us-central1.run.app

Open it on two phones (or two browser tabs), pick the same channel, give one
rider a different language, then hold the big button on one and say
"black ice on the bridge".  The other side plays the clip, shows the
translation, and a ghost pin appears on the map.  Say "the bridge is clear
now" to lay it to rest.  Microphone and location permission are needed.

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
| `GOOGLE_APPLICATION_CREDENTIALS` | Path to a Google credentials JSON file (service account or `gcloud auth application-default login` output) |
| `GCP_PROJECT` | Google Cloud project ID that owns the Vertex AI quota |
| `GCP_LOCATION` | Vertex AI region, e.g. `us-central1` (default: `global`) |
| `GEMINI_MODEL` | Gemini model name (default: `gemini-2.5-flash-preview-04-17`) |
| `GEMINI_THINKING` | Thinking budget: `LOW` (default), `OFF`, or `MEDIUM` |
| `SPIRIT_STUB_SCRIPT` | Path to a JSON file mapping clip ids to canned readings (demo/tests) |

When `GCP_PROJECT` or `GOOGLE_APPLICATION_CREDENTIALS` is absent the server
starts normally and uses an offline stub — transcripts read "(offline)" and no
ghost pins are created.  All tests run in this mode.

---

## Deploying (Cloud Run)

The live demo runs on Google Cloud Run from the included `Dockerfile`.  The
hub keeps channels in memory, so the service is pinned to one instance.

```bash
gcloud run deploy ghost-rider-cb --source . --region us-central1   --no-invoker-iam-check --max-instances 1 --timeout 3600   --no-cpu-throttling --session-affinity   --set-env-vars GCP_PROJECT=<project>,GEMINI_MODEL=<model>,GOOGLE_APPLICATION_CREDENTIALS=/secrets/adc.json   --set-secrets /secrets/adc.json=<secret>:latest
```

`--no-cpu-throttling` matters: Spirit Box runs as a background task after the
upload returns, and a throttled instance starves it.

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

This section is a factual record of the build. Session logs referred to below
were kept locally; every application commit after the first one is prefixed
`Kiro:` and was produced by a Kiro CLI session.

### Kiro CLI, headless, one task per session
The whole app was implemented with **Kiro CLI (3.6)** running the custom agent
`ghost-builder` non-interactively, one spec task (or one fix) per session —
eleven sessions in total (tasks 1–3, 4–5, 6–8, 9–10, then quality, UI, auth,
performance, request-hedging and two demo-recording fixes). Kiro IDE, Kiro Web, Kiro Crew, MCP
servers and Kiro powers were **not** used.

### Spec first
`.kiro/specs/ghost-rider-cb/` (`requirements.md`, `design.md`, `tasks.md`) was
committed before any code (commit `a1f21a1`). Each session was told only
"do task N"; the agent read the spec, wrote tests first where the task said so,
and ticked the box in `tasks.md`. When behaviour had to change, the spec changed
first: e.g. Requirement 4.3 went from a fixed 8 s AI timeout to a hedged
request (second identical request after 6 s, 20 s total budget) and only then
was the code changed (commit `4c4c3ec`).

Compared with prompting freely, the spec kept nine separate sessions
consistent: no session had to be told the hazard list, the pin lifetimes or the
no-database rule again.

### Steering
`.kiro/steering/` holds `product.md` (who the riders are, the glove / night
constraints), `tech.md` (FastAPI, no build step, no database, credentials only
from environment variables) and `structure.md` (file layout). The custom agent
loads all three as resources, so task prompts stayed one line long.

### Custom agent and agent hooks
`.kiro/agents/ghost-builder.json` restricts tools to file read/write, grep,
glob and shell, and defines two CLI agent hooks that ran in every session:
- `agentSpawn` → `git status --short`, so the agent starts by seeing what is
  uncommitted;
- `stop` → the test suite, so every session ends with a pass/fail line.

### IDE hooks (written, not exercised)
`.kiro/hooks/` contains three IDE hooks — secret guard, property tests on logic
edits, and a glove/night legibility check. They trigger on file saves in
**Kiro IDE**; because the build ran in the CLI they did not fire during this
build. They are kept so the next contributor who opens the repo in the IDE
gets them.

### Property-based testing
Hypothesis covers the two pure modules: 4 properties for ghost pins (opacity
in [0, 1] and never increasing, no two live pins of one type within 150 m,
monotonic expiry, clear rules) and 4 for the channel hub (a sender never hears
their own clip, every other rider on the channel does, language set matches the
riders, channels are isolated). Current suite: **135 passed, 1 skipped** (the
skipped test needs live cloud credentials).

### Measured, not assumed
- **Spirit Box accuracy** — 10 hand-written radio calls in Korean, English and
  Vietnamese were run against the live model after each fix:
  2/10 (HTTP transport missing, failing silently) → 6/10 (translation schema,
  null hazards) → **10/10** (required `hazard_type`, lower thinking level).
- **Talk-to-play latency** (upload until the other phone is ready to play,
  20 runs): local Wi-Fi median 0.92 s / max 0.99 s; through a public tunnel
  median 1.23 s / max 1.43 s. Voice is delivered before the AI reading, which
  takes 3.6–5.1 s.
- Recording the demo with two headless phones (fake microphone fed from a
  WAV file, real server, real model) exposed two more bugs: English-speaking
  riders were excluded from translation, and the open map was hidden under the
  push-to-talk button. Kiro fixed both (commits `dc5f4e5`, `edab8f8`); its
  first layout fix covered the map with the radio face, which the next
  recording caught.
- The latency test exposed a ~1 s event-loop stall right after each upload
  (token minting and file writes on the loop); Kiro moved them off the loop and
  added a regression test (commit `e8fad43`).

### Other tools
The spec, steering files and live measurements were prepared with a separate
AI coding assistant (Claude Code), which also launched the Kiro sessions.
Application code and tests were written by Kiro.  The `Dockerfile` and the
Cloud Run deployment were done by Claude Code.
