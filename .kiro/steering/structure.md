---
inclusion: always
---
# Repository layout

```
server/
  app.py          FastAPI app, HTTP routes, WebSocket hub
  hub.py          channel membership and broadcast (pure, testable)
  ghosts.py       hazard pins: create, merge nearby duplicates, refresh, expire (pure, testable)
  spirit_box.py   Gemini call + offline stub, returns a SpiritReading dataclass
  store.py        JSON snapshot + clip files, 24 h clip expiry
web/
  index.html      single page: radio face, PTT button, map drawer
  app.js          WebSocket client, recorder, auto-play queue, headset button
  radio.js        Web Audio squelch / static / roger beep
  map.js          Leaflet map and ghost pins
  style.css
  manifest.webmanifest, sw.js, icons/
tests/            pytest + hypothesis
data/             runtime only, git-ignored
```

- Keep modules small (< 300 lines). Pure logic lives in `hub.py` and `ghosts.py` so it can be property-tested.
- Comments explain *why*, not *what*. English only in code and docs.
