"""
Channel membership: join, leave, targets, languages, listener count.

The Hub is intentionally pure — it holds no WebSocket references and does no I/O.
Socket sending lives in app.py so this module stays fully testable.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class Rider:
    rider_id: str
    handle: str
    lang: str


class Hub:
    """
    Tracks which riders are on which channels.

    channel → { rider_id → Rider }
    """

    def __init__(self) -> None:
        # Two-level dict: channel_id → {rider_id → Rider}
        self._channels: dict[str, dict[str, Rider]] = {}

    # ── Membership ────────────────────────────────────────────────────────────

    def join(self, channel: str, rider_id: str, handle: str, lang: str) -> Rider:
        """
        Add or update a rider on a channel.

        Re-joining with new handle/lang replaces the old entry — the client may
        reconnect with updated preferences.
        """
        if channel not in self._channels:
            self._channels[channel] = {}
        rider = Rider(rider_id=rider_id, handle=handle, lang=lang)
        self._channels[channel][rider_id] = rider
        return rider

    def leave(self, channel: str, rider_id: str) -> None:
        """Remove a rider from a channel. Silent if the rider is not present."""
        channel_riders = self._channels.get(channel)
        if channel_riders is not None:
            channel_riders.pop(rider_id, None)
            # Clean up empty channel entries to avoid unbounded memory growth.
            if not channel_riders:
                del self._channels[channel]

    # ── Queries ───────────────────────────────────────────────────────────────

    def targets(self, channel: str, exclude: str) -> dict[str, Rider]:
        """
        Return all riders on *channel* except *exclude*.

        Used by app.py to find WebSocket targets for broadcast — the actual
        send is performed there to keep this module I/O-free.
        """
        channel_riders = self._channels.get(channel, {})
        return {rid: r for rid, r in channel_riders.items() if rid != exclude}

    def languages(self, channel: str) -> set[str]:
        """Return the set of preferred languages of all riders currently on the channel."""
        channel_riders = self._channels.get(channel, {})
        return {r.lang for r in channel_riders.values()}

    def listener_count(self, channel: str) -> int:
        """Number of riders currently joined to a channel."""
        return len(self._channels.get(channel, {}))

    def get_rider(self, channel: str, rider_id: str) -> Optional[Rider]:
        """Look up a specific rider, or None if not found."""
        return self._channels.get(channel, {}).get(rider_id)

    def all_channels(self) -> list[str]:
        """Return all channel ids that currently have at least one rider."""
        return list(self._channels.keys())
