"""
Ghost pin engine: create, merge nearby duplicates, refresh, expire, opacity.

All methods are pure with respect to external I/O — they only mutate the in-memory
GhostBook, so they are fully testable without a network or database.
"""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

# ── Lifetimes (minutes) per hazard type — Requirement 5.2 ────────────────────
HAZARD_LIFETIMES: dict[str, int] = {
    "ice": 180,
    "flood": 120,
    "closed_entrance": 240,
    "police_check": 45,
    "crash": 60,
    "road_work": 480,
    "dangerous_dog": 60,
    "other": 60,
}

# Within this radius (metres) a new report merges into an existing ghost.
MERGE_RADIUS_M = 150

# Within this radius (metres) the client warns the rider — checked client-side.
WARN_RADIUS_M = 300


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class Ghost:
    id: str
    type: str
    severity: int           # 1–3
    summary: str
    lat: float
    lon: float
    created_at: datetime
    expires_at: datetime
    confirmations: int = 1
    # rider_ids that have reported "cleared" for this ghost
    clears: list[str] = field(default_factory=list)


# ── Geometry ──────────────────────────────────────────────────────────────────

def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great-circle distance in metres between two WGS-84 points."""
    R = 6_371_000  # Earth's mean radius in metres
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


# ── GhostBook ─────────────────────────────────────────────────────────────────

class GhostBook:
    """
    In-memory store of live ghost pins.

    Designed to be pure: callers pass `now` explicitly so tests can freeze time.
    """

    def __init__(self) -> None:
        # id → Ghost for all ghosts that have not been explicitly removed.
        # Expired ghosts are lazily cleaned by expire() / live().
        self._ghosts: dict[str, Ghost] = {}

    # ── Public API ────────────────────────────────────────────────────────────

    def report(
        self,
        htype: str,
        severity: int,
        summary: str,
        lat: float,
        lon: float,
        now: datetime,
    ) -> tuple[Ghost, str]:
        """
        Record a hazard report.

        Returns (ghost, "created") or (ghost, "merged") depending on whether a
        nearby live ghost of the same type already exists.
        """
        lifetime = HAZARD_LIFETIMES.get(htype, HAZARD_LIFETIMES["other"])
        expires_at = now + timedelta(minutes=lifetime)

        existing = self._find_nearby(htype, lat, lon, now)
        if existing:
            # Merge: refresh lifetime and increment confirmation count.
            existing.expires_at = expires_at
            existing.confirmations += 1
            # Update location to the new report position so the pin stays
            # accurate as riders report from slightly different spots.
            existing.lat = lat
            existing.lon = lon
            return existing, "merged"

        ghost = Ghost(
            id=str(uuid.uuid4()),
            type=htype,
            severity=severity,
            summary=summary,
            lat=lat,
            lon=lon,
            created_at=now,
            expires_at=expires_at,
        )
        self._ghosts[ghost.id] = ghost
        return ghost, "created"

    def clear(
        self,
        lat: float,
        lon: float,
        rider_id: str,
        now: datetime,
    ) -> Optional[Ghost]:
        """
        Register a "cleared" report near (lat, lon).

        Clear rules (Requirement 5.4):
        - If the ghost has fewer than 3 confirmations, one clear removes it.
        - If confirmations >= 3, two *distinct* rider_ids are needed.

        Returns the removed Ghost on success, None otherwise.
        """
        target = self._find_nearest_live(lat, lon, now)
        if target is None:
            return None

        # Deduplicate: ignore a second clear from the same rider.
        if rider_id not in target.clears:
            target.clears.append(rider_id)

        threshold = 2 if target.confirmations >= 3 else 1
        if len(target.clears) >= threshold:
            del self._ghosts[target.id]
            return target
        return None

    def expire(self, now: datetime) -> list[Ghost]:
        """Remove all ghosts whose expires_at <= now. Returns the removed ghosts."""
        gone = [g for g in self._ghosts.values() if g.expires_at <= now]
        for g in gone:
            del self._ghosts[g.id]
        return gone

    def live(self, now: datetime) -> list[Ghost]:
        """Return all ghosts that have not yet expired."""
        return [g for g in self._ghosts.values() if g.expires_at > now]

    def opacity(self, ghost: Ghost, now: datetime) -> float:
        """
        Linear fade from 1.0 at creation to 0.0 at expiry (clamped to [0, 1]).

        The fade gives riders a visual hint that older hazards are less certain.
        """
        total = (ghost.expires_at - ghost.created_at).total_seconds()
        if total <= 0:
            return 0.0
        remaining = (ghost.expires_at - now).total_seconds()
        return max(0.0, min(1.0, remaining / total))

    def get(self, ghost_id: str) -> Optional[Ghost]:
        return self._ghosts.get(ghost_id)

    # ── Private helpers ───────────────────────────────────────────────────────

    def _find_nearby(
        self, htype: str, lat: float, lon: float, now: datetime
    ) -> Optional[Ghost]:
        """Return the first live ghost of *htype* within MERGE_RADIUS_M, or None."""
        for g in self.live(now):
            if g.type == htype and haversine(lat, lon, g.lat, g.lon) <= MERGE_RADIUS_M:
                return g
        return None

    def _find_nearest_live(self, lat: float, lon: float, now: datetime) -> Optional[Ghost]:
        """Return the nearest live ghost within MERGE_RADIUS_M, or None."""
        best: Optional[Ghost] = None
        best_d = float("inf")
        for g in self.live(now):
            d = haversine(lat, lon, g.lat, g.lon)
            if d <= MERGE_RADIUS_M and d < best_d:
                best_d = d
                best = g
        return best
