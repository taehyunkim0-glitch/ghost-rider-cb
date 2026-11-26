"""
ghost_riders.py — Demo bot: simulated riders moving along a route.

Each simulated rider joins the channel over WebSocket and, on a timer, uploads
a pre-recorded WAV clip from demo/clips/*.wav while advancing along a short
loop near a given map centre.  This lets a single person demo the full channel
experience (PTT broadcast, Spirit Box readings, ghost pins) without needing
real riders.

Usage
-----
    python scripts/ghost_riders.py \\
        --base-url http://localhost:8000 \\
        --channel 13 \\
        --center 51.5074,-0.1278 \\
        --interval 8

Arguments
---------
--base-url   Server root URL (default: http://localhost:8000)
--channel    Channel number to join (default: 13)
--center     Latitude,longitude of route centre (default: 51.5074,-0.1278 — London)
--interval   Seconds between clip uploads per rider (default: 8)
--clips-dir  Directory that holds demo WAV files (default: demo/clips)
--riders     Number of simulated riders (default: 3, max: len(HANDLES))

Clip files
----------
The script looks for *.wav files under --clips-dir.  If none exist it
generates a minimal set of synthetic single-tone WAV clips on first run so
the demo works out of the box.

Environment
-----------
The server must be running.  No special environment variables are needed for
this script itself; the server will use its offline Spirit Box stub unless
real Vertex AI credentials are configured.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import logging
import math
import pathlib
import random
import struct
import wave
import sys
import json
from typing import Optional

try:
    import httpx
    import websockets  # type: ignore[import]
except ImportError as exc:
    sys.exit(
        f"Missing dependency: {exc.name}.\n"
        "Install with:  pip install httpx websockets"
    )

logger = logging.getLogger("ghost_riders")

# ── Simulated rider identities ────────────────────────────────────────────────

HANDLES = ["Moonrider", "Banshee", "Lantern", "Specter", "Wraith", "Harbinger"]
LANGS   = ["en", "pl", "ko", "es", "vi", "en"]


# ── Route generation ──────────────────────────────────────────────────────────

def _route_waypoints(
    center_lat: float, center_lon: float, n: int = 8, radius_km: float = 0.4
) -> list[tuple[float, float]]:
    """
    Return n evenly-spaced points on a small circle around the centre.

    The radius in degrees is approximated from km (accurate enough for a demo).
    lat/lon are rounded to 4 decimal places to match server privacy rules.
    """
    lat_deg = radius_km / 111.0
    lon_deg = radius_km / (111.0 * math.cos(math.radians(center_lat)))
    pts = []
    for i in range(n):
        angle = 2 * math.pi * i / n
        lat = round(center_lat + lat_deg * math.sin(angle), 4)
        lon = round(center_lon + lon_deg * math.cos(angle), 4)
        pts.append((lat, lon))
    return pts


# ── Synthetic WAV clip generator ──────────────────────────────────────────────

def _sine_wav(
    freq: float = 440.0,
    duration_s: float = 1.5,
    sample_rate: int = 16_000,
    amplitude: float = 0.4,
) -> bytes:
    """
    Generate a mono 16-bit PCM WAV bytestring — a pure sine tone.

    These serve as stand-in voice clips for demo purposes.  They carry no
    speech content and no copyrighted material.
    """
    n_samples = int(sample_rate * duration_s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)        # 16-bit
        wf.setframerate(sample_rate)
        for i in range(n_samples):
            val = int(amplitude * 32767 * math.sin(2 * math.pi * freq * i / sample_rate))
            wf.writeframes(struct.pack("<h", val))
    return buf.getvalue()


# Canned clip metadata: each entry describes what the Spirit Box stub should say.
# The file name is used as the stub key when SPIRIT_STUB_SCRIPT is set.
_CLIP_SPECS = [
    {"name": "chatter.wav",      "freq": 350, "dur": 1.6},
    {"name": "ice_warning.wav",  "freq": 480, "dur": 2.0},
    {"name": "flood_warn.wav",   "freq": 320, "dur": 1.8},
    {"name": "checkpoint.wav",   "freq": 560, "dur": 1.5},
    {"name": "crash_ahead.wav",  "freq": 440, "dur": 2.2},
    {"name": "road_work.wav",    "freq": 400, "dur": 1.7},
    {"name": "all_clear.wav",    "freq": 600, "dur": 1.4},
    {"name": "greeting.wav",     "freq": 300, "dur": 1.3},
]


def ensure_demo_clips(clips_dir: pathlib.Path) -> list[pathlib.Path]:
    """
    Return all WAV files in clips_dir, generating synthetic ones if none exist.
    """
    clips_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(clips_dir.glob("*.wav"))
    if existing:
        return existing

    logger.info("No demo clips found — generating synthetic WAV files in %s", clips_dir)
    generated = []
    for spec in _CLIP_SPECS:
        wav_bytes = _sine_wav(freq=spec["freq"], duration_s=spec["dur"])
        path = clips_dir / spec["name"]
        path.write_bytes(wav_bytes)
        generated.append(path)
        logger.debug("Generated %s (%d bytes)", path.name, len(wav_bytes))
    return generated


# ── HTTP / WS helpers ─────────────────────────────────────────────────────────

def _ws_url(base_url: str, channel: str, handle: str, lang: str) -> str:
    """Convert an HTTP base URL to a WS URL for the /ws endpoint."""
    ws_base = base_url.replace("https://", "wss://").replace("http://", "ws://")
    return (
        f"{ws_base}/ws"
        f"?channel={channel}"
        f"&handle={handle}"
        f"&lang={lang}"
    )


async def _upload_clip(
    client: httpx.AsyncClient,
    base_url: str,
    clip_path: pathlib.Path,
    channel: str,
    rider_id: str,
    handle: str,
    lat: float,
    lon: float,
) -> Optional[dict]:
    """POST a clip to /api/clips; return the JSON response or None on failure."""
    wav_bytes = clip_path.read_bytes()
    # Rough duration from file size and sample rate (16 kHz, 16-bit mono)
    duration_ms = max(500, len(wav_bytes) * 1000 // (16_000 * 2))

    try:
        resp = await client.post(
            f"{base_url}/api/clips",
            files={"audio": (clip_path.name, wav_bytes, "audio/wav")},
            data={
                "channel":     channel,
                "rider_id":    rider_id,
                "handle":      handle,
                "duration_ms": str(duration_ms),
                "lat":         str(lat),
                "lon":         str(lon),
            },
            timeout=15.0,
        )
        if resp.status_code == 201:
            return resp.json()
        logger.warning(
            "[%s] Upload rejected %s: %s", handle, resp.status_code, resp.text[:200]
        )
    except Exception as exc:
        logger.warning("[%s] Upload error: %s", handle, exc)
    return None


# ── Rider coroutine ───────────────────────────────────────────────────────────

async def _run_rider(
    idx: int,
    base_url: str,
    channel: str,
    clips: list[pathlib.Path],
    waypoints: list[tuple[float, float]],
    interval: float,
) -> None:
    """
    Single simulated rider: connect WS, listen for events, upload clips on timer.

    The rider cycles through waypoints and clips independently, staggered by
    ``idx * interval / n_riders`` so transmissions don't all land at once.
    """
    handle = HANDLES[idx % len(HANDLES)]
    lang   = LANGS[idx % len(LANGS)]
    ws_url = _ws_url(base_url, channel, handle, lang)
    rider_id: Optional[str] = None

    # Stagger start so riders don't all upload simultaneously
    n_riders = max(1, len(HANDLES))
    await asyncio.sleep(idx * interval / n_riders)

    clip_cycle   = 0
    waypoint_idx = idx % len(waypoints)  # each rider starts at a different point

    async with httpx.AsyncClient() as http_client:
        while True:
            try:
                async with websockets.connect(ws_url) as ws:
                    logger.info("[%s] Connected to channel %s", handle, channel)

                    # Read hello message to get rider_id
                    raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    msg = json.loads(raw)
                    if msg.get("event") == "hello":
                        rider_id = msg.get("rider_id", handle)
                        logger.info(
                            "[%s] rider_id=%s  listeners=%s",
                            handle, rider_id, msg.get("listeners"),
                        )

                    # Interleave WS reads with timed uploads
                    async def _listen():
                        """Log incoming events (non-blocking, runs alongside uploads)."""
                        async for raw_msg in ws:
                            try:
                                ev = json.loads(raw_msg)
                                evt = ev.get("event", "?")
                                if evt == "clip":
                                    who = ev.get("clip", {}).get("handle", "?")
                                    logger.debug("[%s] ← clip from %s", handle, who)
                                elif evt == "reading":
                                    tx = ev.get("transcript", "")
                                    logger.info("[%s] ← reading: %s", handle, tx[:80])
                                elif evt == "ghost":
                                    gtype = ev.get("ghost", {}).get("type", "?")
                                    logger.info("[%s] ← ghost: %s", handle, gtype)
                            except Exception:
                                pass

                    async def _upload_loop():
                        nonlocal clip_cycle, waypoint_idx
                        while True:
                            await asyncio.sleep(interval)
                            clip  = clips[clip_cycle % len(clips)]
                            lat, lon = waypoints[waypoint_idx % len(waypoints)]
                            logger.info(
                                "[%s] uploading %s at (%s, %s)",
                                handle, clip.name, lat, lon,
                            )
                            result = await _upload_clip(
                                http_client, base_url, clip, channel,
                                rider_id or handle, handle, lat, lon,
                            )
                            if result:
                                logger.debug("[%s] uploaded → %s", handle, result.get("id", "?"))
                            clip_cycle   += 1
                            waypoint_idx += 1

                    # Run listener and uploader concurrently; stop both on WS close
                    listen_task  = asyncio.create_task(_listen())
                    upload_task  = asyncio.create_task(_upload_loop())
                    done, pending = await asyncio.wait(
                        [listen_task, upload_task],
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for t in pending:
                        t.cancel()

            except (websockets.exceptions.ConnectionClosed,
                    websockets.exceptions.InvalidStatusCode,
                    OSError) as exc:
                logger.warning("[%s] Disconnected: %s — retrying in 5 s", handle, exc)
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                logger.info("[%s] Rider stopped.", handle)
                return
            except Exception as exc:
                logger.error("[%s] Unexpected error: %s — retrying in 10 s", handle, exc)
                await asyncio.sleep(10)


# ── Entry point ───────────────────────────────────────────────────────────────

async def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description="Ghost Rider CB demo: simulated riders moving along a route.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--base-url",  default="http://localhost:8000",
                        help="Server root URL")
    parser.add_argument("--channel",   default="13",
                        help="Channel number to join")
    parser.add_argument("--center",    default="51.5074,-0.1278",
                        metavar="LAT,LON",
                        help="Lat,lon of the route centre")
    parser.add_argument("--interval",  type=float, default=8.0,
                        help="Seconds between clip uploads per rider")
    parser.add_argument("--clips-dir", default="demo/clips",
                        help="Directory containing *.wav demo clips")
    parser.add_argument("--riders",    type=int, default=3,
                        help=f"Number of simulated riders (1–{len(HANDLES)})")
    parser.add_argument("--verbose",   action="store_true",
                        help="Enable DEBUG logging")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(message)s",
        datefmt="%H:%M:%S",
    )

    # Parse centre
    try:
        lat_s, lon_s = args.center.split(",")
        center_lat, center_lon = float(lat_s), float(lon_s)
    except ValueError:
        sys.exit("--center must be in the form LAT,LON, e.g. 51.5074,-0.1278")

    n_riders = max(1, min(args.riders, len(HANDLES)))
    clips_dir = pathlib.Path(args.clips_dir)
    clips = ensure_demo_clips(clips_dir)
    waypoints = _route_waypoints(center_lat, center_lon)

    logger.info(
        "Starting %d simulated rider(s) on channel %s — interval %.1f s",
        n_riders, args.channel, args.interval,
    )
    logger.info("Route centre: %.4f, %.4f  |  %d waypoints", center_lat, center_lon, len(waypoints))
    logger.info("Clips: %s", ", ".join(c.name for c in clips[:5]))
    if len(clips) > 5:
        logger.info("  … and %d more", len(clips) - 5)

    tasks = [
        asyncio.create_task(
            _run_rider(i, args.base_url, args.channel, clips, waypoints, args.interval)
        )
        for i in range(n_riders)
    ]
    try:
        await asyncio.gather(*tasks)
    except KeyboardInterrupt:
        logger.info("Interrupted — stopping riders.")
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
