"""
FastAPI application: HTTP routes, WebSocket hub, background Spirit Box task.

Delivery pipeline (Requirement 2.3, 4.1):
  POST /api/clips → validate → save → broadcast clip → return 201
                                └─ asyncio background task → Spirit Box
                                                           → broadcast reading
                                                           → ghost events
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import pathlib
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from server.ghosts import GhostBook
from server.hub import Hub
from server.spirit_box import read as spirit_read
from server.store import ClipStore, ValidationError

logger = logging.getLogger(__name__)

# ── Shared state ──────────────────────────────────────────────────────────────

hub = Hub()
ghost_book = GhostBook()
store = ClipStore()

# rider_id → WebSocket, maintained alongside hub membership
_sockets: dict[str, WebSocket] = {}


# ── Lifespan: background tasks ────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(application: FastAPI):
    """Start periodic background tasks when the server boots."""
    purge_task = asyncio.create_task(_periodic_purge())
    ghost_task = asyncio.create_task(_periodic_ghost_snapshot())
    try:
        yield
    finally:
        purge_task.cancel()
        ghost_task.cancel()


async def _periodic_purge(interval: int = 600) -> None:
    """Purge clips older than 24 h every 10 minutes."""
    while True:
        await asyncio.sleep(interval)
        removed = store.purge_old()
        if removed:
            logger.info("Purged %d old clips", removed)


async def _periodic_ghost_snapshot(interval: int = 30) -> None:
    """Snapshot live ghosts to disk every 30 seconds."""
    while True:
        await asyncio.sleep(interval)
        now = datetime.now(tz=timezone.utc)
        live = ghost_book.live(now)
        store.snapshot_ghosts([dataclasses.asdict(g) for g in live])


# ── App ───────────────────────────────────────────────────────────────────────

app = FastAPI(title="Ghost Rider CB", lifespan=lifespan)


# ── WebSocket helpers ─────────────────────────────────────────────────────────

async def _send(ws: WebSocket, event: str, payload: dict) -> bool:
    """
    Send a JSON event frame.  Returns False if the send fails so the caller
    can drop the rider from the hub rather than propagating exceptions.
    """
    try:
        await ws.send_text(json.dumps({"event": event, **payload}))
        return True
    except Exception:  # noqa: BLE001
        return False


async def _broadcast(channel: str, exclude: str, event: str, payload: dict) -> None:
    """Send an event to every rider on the channel except the excluded one."""
    targets = hub.targets(channel, exclude=exclude)
    dead: list[str] = []
    for rider_id, _rider in targets.items():
        ws = _sockets.get(rider_id)
        if ws is None:
            dead.append(rider_id)
            continue
        ok = await _send(ws, event, payload)
        if not ok:
            dead.append(rider_id)
    for rid in dead:
        _evict(rid, channel)


async def _broadcast_all(channel: str, event: str, payload: dict) -> None:
    """Send an event to every rider on the channel (no exclusion)."""
    all_riders = hub.targets(channel, exclude="__nobody__")
    dead: list[str] = []
    for rider_id in all_riders:
        ws = _sockets.get(rider_id)
        if ws is None:
            dead.append(rider_id)
            continue
        ok = await _send(ws, event, payload)
        if not ok:
            dead.append(rider_id)
    for rid in dead:
        _evict(rid, channel)


def _evict(rider_id: str, channel: str) -> None:
    """Remove a disconnected rider from hub and socket table."""
    hub.leave(channel, rider_id)
    _sockets.pop(rider_id, None)


def _ghost_dict(ghost, now: datetime) -> dict:
    """Serialise a Ghost to a JSON-safe dict including current opacity."""
    d = dataclasses.asdict(ghost)
    d["opacity"] = ghost_book.opacity(ghost, now)
    # datetime objects → ISO strings
    d["created_at"] = ghost.created_at.isoformat()
    d["expires_at"] = ghost.expires_at.isoformat()
    return d


# ── Background enrichment task ────────────────────────────────────────────────

async def _enrich_clip(
    clip_id: str,
    channel: str,
    rider_id: str,
    audio: bytes,
    mime: str,
    lat: Optional[float],
    lon: Optional[float],
) -> None:
    """
    Call the Spirit Box and broadcast reading + ghost events.

    This runs as a background task so it never delays the initial clip broadcast.
    """
    now = datetime.now(tz=timezone.utc)
    # Pass ALL channel languages so every rider gets a translation in their
    # language, including English speakers.  Subtracting "en" was the bug:
    # an English-speaking rider received the raw (possibly Korean) transcript
    # instead of an English translation.  A redundant translation back into
    # the clip's own detected language is harmless — the client just ignores it
    # when translations[myLang] equals the transcript.
    target_langs = list(hub.languages(channel))

    reading = await spirit_read(audio, mime, target_langs, clip_id=clip_id)

    reading_payload = {
        "clip_id": reading.clip_id,
        "transcript": reading.transcript,
        "lang": reading.lang,
        "translations": reading.translations,
        "silent": reading.silent,
        "hazard": dataclasses.asdict(reading.hazard) if reading.hazard else None,
    }
    # Send reading to ALL riders on the channel (including the sender, so they see their transcript)
    await _broadcast_all(channel, "reading", reading_payload)

    # Ghost creation / update
    if reading.hazard and not reading.hazard.cleared and lat is not None and lon is not None:
        h = reading.hazard
        ghost, action = ghost_book.report(h.type, h.severity, h.summary, lat, lon, now)
        ghost_payload = _ghost_dict(ghost, now)
        await _broadcast_all(channel, "ghost", {"ghost": ghost_payload, "action": action})

    elif reading.hazard and reading.hazard.cleared and lat is not None and lon is not None:
        removed = ghost_book.clear(lat, lon, rider_id, now)
        if removed:
            await _broadcast_all(channel, "ghost_gone", {"id": removed.id})

    # Expire stale ghosts and notify
    gone = ghost_book.expire(now)
    for g in gone:
        await _broadcast_all(channel, "ghost_gone", {"id": g.id})


# ── Routes ────────────────────────────────────────────────────────────────────

@app.post("/api/clips", status_code=201)
async def upload_clip(
    audio: UploadFile,
    channel: str = Form(...),
    rider_id: str = Form(...),
    handle: str = Form(...),
    duration_ms: int = Form(...),
    lat: Optional[float] = Form(None),
    lon: Optional[float] = Form(None),
) -> JSONResponse:
    """
    Accept a voice clip, validate it, persist it, and broadcast to channel.
    Spirit Box enrichment happens in a background task.
    """
    audio_bytes = await audio.read()
    mime = audio.content_type or "audio/webm"

    try:
        store.validate(audio_bytes, mime, duration_ms)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # write_bytes inside save() is synchronous disk I/O; push it off the loop
    # so other coroutines (e.g. clip GETs) are not stalled during the write.
    meta = await asyncio.to_thread(
        store.save,
        audio_bytes,
        mime,
        channel,
        rider_id,
        handle,
        duration_ms,
        lat,
        lon,
    )

    clip_url = f"/clips/{meta.id}"
    clip_payload = {
        "clip": {
            "id": meta.id,
            "channel": meta.channel,
            "rider_id": meta.rider_id,
            "handle": meta.handle,
            "mime": meta.mime,
            "duration_ms": meta.duration_ms,
            "lat": meta.lat,
            "lon": meta.lon,
            "created_at": meta.created_at,
        },
        "url": clip_url,
    }

    # Broadcast to all OTHER riders immediately — before any AI work.
    await _broadcast(channel, exclude=rider_id, event="clip", payload=clip_payload)

    # Spirit Box runs in the background; never blocks the response.
    asyncio.create_task(
        _enrich_clip(meta.id, channel, rider_id, audio_bytes, mime, meta.lat, meta.lon)
    )

    return JSONResponse({"id": meta.id, "url": clip_url}, status_code=201)


@app.get("/clips/{clip_id}")
async def serve_clip(clip_id: str):
    """Serve a stored audio clip by its ID."""
    meta = store.get_meta(clip_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Clip not found")
    path = store.clip_path(clip_id)
    if path is None:
        raise HTTPException(status_code=404, detail="Clip file missing")
    return FileResponse(str(path), media_type=meta.mime)


@app.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    channel: str = "13",
    handle: str = "Rider",
    lang: str = "en",
):
    """
    WebSocket per rider.  Query params: channel, handle, lang.
    Sends `hello` on connect, `presence` on joins/leaves, `ghosts` with live pins.
    """
    await websocket.accept()
    rider_id = str(uuid.uuid4())
    hub.join(channel, rider_id, handle, lang)
    _sockets[rider_id] = websocket

    # Greet the new rider
    listeners = hub.listener_count(channel)
    await _send(websocket, "hello", {"rider_id": rider_id, "listeners": listeners})

    # Send all current live ghosts
    now = datetime.now(tz=timezone.utc)
    live = ghost_book.live(now)
    await _send(websocket, "ghosts", {"list": [_ghost_dict(g, now) for g in live]})

    # Notify everyone (including the new rider) of updated listener count
    await _broadcast_all(channel, "presence", {"listeners": listeners})

    try:
        while True:
            # Keep the connection alive; the client does not send data over WS
            # (clips go via POST /api/clips).  Any text received is ignored.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _evict(rider_id, channel)
        new_count = hub.listener_count(channel)
        await _broadcast_all(channel, "presence", {"listeners": new_count})


# ── Static files (web/) ───────────────────────────────────────────────────────

_web_dir = pathlib.Path(__file__).parent.parent / "web"
if _web_dir.exists():
    app.mount("/", StaticFiles(directory=str(_web_dir), html=True), name="static")
