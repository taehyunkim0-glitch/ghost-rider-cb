"""
Clip store: write audio files to data/clips/, keep metadata in memory,
snapshot ghost state to data/state.json, purge clips older than 24 hours.

All I/O is in this module; ghosts.py and hub.py stay pure.
"""
from __future__ import annotations

import json
import logging
import os
import pathlib
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

DATA_DIR = pathlib.Path("data")
CLIPS_DIR = DATA_DIR / "clips"
STATE_FILE = DATA_DIR / "state.json"
CLIP_MAX_AGE = timedelta(hours=24)

# Allowed audio MIME types
ALLOWED_MIMES = {
    "audio/webm",
    "audio/webm;codecs=opus",
    "audio/mp4",
    "audio/mp4;codecs=aac",
    "audio/ogg",
    "audio/ogg;codecs=opus",
    "audio/mpeg",
    "audio/aac",
    # WAV — sent by the demo bot and some browsers
    "audio/wav",
    "audio/x-wav",
}

# Clip limits (Requirement 2.4)
MIN_DURATION_MS = 400     # 0.4 seconds
MAX_SIZE_BYTES = 2 * 1024 * 1024  # 2 MB


@dataclass
class ClipMeta:
    id: str
    channel: str
    rider_id: str
    handle: str
    mime: str
    duration_ms: int
    # location rounded to 4 decimal places — Requirement 7.3
    lat: Optional[float]
    lon: Optional[float]
    created_at: str   # ISO-8601


class ValidationError(ValueError):
    """Raised when an uploaded clip fails validation rules."""


class ClipStore:
    """
    Manages clip files and metadata.

    Uses an in-memory dict for fast lookup; the filesystem is the source of truth
    for the actual audio bytes.
    """

    def __init__(self, clips_dir: pathlib.Path = CLIPS_DIR) -> None:
        self._clips_dir = clips_dir
        self._meta: dict[str, ClipMeta] = {}
        self._clips_dir.mkdir(parents=True, exist_ok=True)

    # ── Validation ────────────────────────────────────────────────────────────

    @staticmethod
    def validate(audio: bytes, mime: str, duration_ms: int) -> None:
        """
        Raise ValidationError with a human-readable reason if the clip is invalid.
        Called before writing anything to disk.
        """
        # Strip parameters for the base MIME check
        base_mime = mime.split(";")[0].strip().lower()
        if base_mime not in {m.split(";")[0].strip() for m in ALLOWED_MIMES}:
            raise ValidationError(f"Unsupported audio type: {mime!r}")
        if len(audio) == 0:
            raise ValidationError("Empty audio: clip contains no bytes")
        if len(audio) > MAX_SIZE_BYTES:
            raise ValidationError(
                f"Clip too large: {len(audio)} bytes (max {MAX_SIZE_BYTES})"
            )
        if duration_ms < MIN_DURATION_MS:
            raise ValidationError(
                f"Clip too short: {duration_ms} ms (min {MIN_DURATION_MS})"
            )

    # ── Write / read ──────────────────────────────────────────────────────────

    def save(
        self,
        audio: bytes,
        mime: str,
        channel: str,
        rider_id: str,
        handle: str,
        duration_ms: int,
        lat: Optional[float],
        lon: Optional[float],
        now: Optional[datetime] = None,
    ) -> ClipMeta:
        """
        Persist audio to disk and return a ClipMeta.

        Callers must call validate() first if they want error messages;
        this method writes unconditionally.
        """
        if now is None:
            now = datetime.now(tz=timezone.utc)

        clip_id = str(uuid.uuid4())
        ext = _mime_to_ext(mime)
        path = self._clips_dir / f"{clip_id}.{ext}"
        path.write_bytes(audio)

        meta = ClipMeta(
            id=clip_id,
            channel=channel,
            rider_id=rider_id,
            handle=handle,
            mime=mime,
            duration_ms=duration_ms,
            lat=round(lat, 4) if lat is not None else None,
            lon=round(lon, 4) if lon is not None else None,
            created_at=now.isoformat(),
        )
        self._meta[clip_id] = meta
        return meta

    def get_meta(self, clip_id: str) -> Optional[ClipMeta]:
        return self._meta.get(clip_id)

    def clip_path(self, clip_id: str) -> Optional[pathlib.Path]:
        meta = self._meta.get(clip_id)
        if meta is None:
            return None
        ext = _mime_to_ext(meta.mime)
        path = self._clips_dir / f"{clip_id}.{ext}"
        return path if path.exists() else None

    # ── Purge ─────────────────────────────────────────────────────────────────

    def purge_old(self, now: Optional[datetime] = None) -> int:
        """Delete clips older than 24 hours. Returns the number removed."""
        if now is None:
            now = datetime.now(tz=timezone.utc)
        cutoff = now - CLIP_MAX_AGE
        to_remove = [
            clip_id
            for clip_id, meta in self._meta.items()
            if datetime.fromisoformat(meta.created_at) < cutoff
        ]
        for clip_id in to_remove:
            meta = self._meta.pop(clip_id)
            ext = _mime_to_ext(meta.mime)
            path = self._clips_dir / f"{clip_id}.{ext}"
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("Could not delete clip %s: %s", clip_id, exc)
        return len(to_remove)

    # ── Ghost snapshot ────────────────────────────────────────────────────────

    def snapshot_ghosts(self, ghosts: list[dict]) -> None:
        """Write a JSON snapshot of live ghosts to data/state.json."""
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(
            json.dumps({"ghosts": ghosts}, default=str, indent=2),
            encoding="utf-8",
        )

    def load_ghost_snapshot(self) -> list[dict]:
        """Load the last ghost snapshot, returning an empty list on any error."""
        if not STATE_FILE.exists():
            return []
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            return data.get("ghosts", [])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not load ghost snapshot: %s", exc)
            return []


# ── helpers ───────────────────────────────────────────────────────────────────

def _mime_to_ext(mime: str) -> str:
    base = mime.split(";")[0].strip().lower()
    return {
        "audio/webm": "webm",
        "audio/mp4": "mp4",
        "audio/ogg": "ogg",
        "audio/mpeg": "mp3",
        "audio/aac": "aac",
        "audio/wav": "wav",
        "audio/x-wav": "wav",
    }.get(base, "bin")
