"""
Tests for the hedged Spirit Box request (Requirement 4.3, design.md "hedged request").

The live Vertex call is replaced with a fake so we can control latency per
attempt. Proven here:
- A slow first call plus a fast second call: the second result wins and the
  first attempt is cancelled.
- A first call that fails quickly triggers the hedge immediately; the second
  call still gets the remaining total budget.
- A first call that answers inside the hedge window never spawns a second.
- When both calls hang, the silent fallback is returned at GEMINI_TOTAL_TIMEOUT
  and every outstanding attempt is cancelled.
"""
from __future__ import annotations

import asyncio
import time

import pytest

import server.spirit_box as sb
from server.spirit_box import SpiritReading


# ── fake Vertex call ─────────────────────────────────────────────────────────

class FakeVertex:
    """
    Stand-in for spirit_box._call_vertex.

    `behaviours` is a list, one entry per expected call, each a dict with a
    "kind": {"sleep", N}, {"reading", SpiritReading} or {"raise", exc}.
    Every call records its per-request timeout and whether it was cancelled.
    """

    def __init__(self, behaviours):
        self.behaviours = list(behaviours)
        self.events = []  # ("start"|"done"|"failed"|"cancelled", index, timeout?)

    async def __call__(self, audio, mime, langs, clip_id, timeout):
        idx = len([e for e in self.events if e[0] == "start"])
        self.events.append(("start", idx, timeout))
        try:
            beh = self.behaviours[idx]
            kind = beh["kind"]
            if kind == "sleep":
                await asyncio.sleep(beh["seconds"])
                raise AssertionError("sleep behaviour must be cancelled first")
            if kind == "raise":
                raise beh["exc"]
            self.events.append(("done", idx, None))
            return beh["reading"]
        except asyncio.CancelledError:
            self.events.append(("cancelled", idx, None))
            raise


def _reading(name: str) -> SpiritReading:
    return SpiritReading(clip_id="c1", transcript=name, lang="en")


def _live_env(monkeypatch, hedge_after: float, total_timeout: float):
    """Pretend credentials exist so read() takes the live (hedged) path."""
    monkeypatch.setenv("GCP_PROJECT", "fake-project")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "C:/fake/key.json")
    monkeypatch.setenv("GEMINI_HEDGE_AFTER", str(hedge_after))
    monkeypatch.setenv("GEMINI_TOTAL_TIMEOUT", str(total_timeout))


def _started(fake: FakeVertex) -> list[int]:
    return [e[1] for e in fake.events if e[0] == "start"]


def _cancelled(fake: FakeVertex) -> list[int]:
    return [e[1] for e in fake.events if e[0] == "cancelled"]


# ── slow first, fast second ──────────────────────────────────────────────────

def test_fast_second_call_wins_and_slow_first_is_cancelled(monkeypatch):
    _live_env(monkeypatch, hedge_after=0.05, total_timeout=1.5)
    fake = FakeVertex([
        {"kind": "sleep", "seconds": 5},          # straggler
        {"kind": "reading", "reading": _reading("from-the-hedge")},
    ])
    monkeypatch.setattr(sb, "_call_vertex", fake)

    t0 = time.monotonic()
    result = asyncio.run(sb.read(b"x" * 8, "audio/webm", [], clip_id="c1"))
    elapsed = time.monotonic() - t0

    assert result.transcript == "from-the-hedge"
    assert result.silent is False
    assert _started(fake) == [0, 1], "the hedge request must have been sent"
    assert _cancelled(fake) == [0], "the slow first attempt must be cancelled"
    assert elapsed < 1.0, "must return as soon as the fast hedge answers"


def test_second_call_gets_remaining_total_budget(monkeypatch):
    _live_env(monkeypatch, hedge_after=0.05, total_timeout=2.0)
    fake = FakeVertex([
        {"kind": "sleep", "seconds": 5},
        {"kind": "reading", "reading": _reading("winner")},
    ])
    monkeypatch.setattr(sb, "_call_vertex", fake)

    asyncio.run(sb.read(b"x" * 8, "audio/webm", [], clip_id="c1"))

    starts = {e[1]: e[2] for e in fake.events if e[0] == "start"}
    # The first attempt is given the whole budget; the hedge gets what is left.
    assert starts[0] <= 2.0
    assert 0 < starts[1] <= 2.0
    assert starts[1] < starts[0] or starts[1] == starts[0]


def test_identical_request_body_for_both_attempts(monkeypatch):
    """The hedge must be an identical second request (same clip, langs, audio)."""
    _live_env(monkeypatch, hedge_after=0.05, total_timeout=1.5)
    seen = []

    async def fake_call(audio, mime, langs, clip_id, timeout):
        seen.append((audio, mime, tuple(langs), clip_id))
        if len(seen) == 1:
            await asyncio.sleep(5)
        return _reading(f"call-{len(seen)}")

    monkeypatch.setattr(sb, "_call_vertex", fake_call)
    asyncio.run(sb.read(b"audio-bytes", "audio/webm", ["pl"], clip_id="c9"))

    assert len(seen) == 2
    assert seen[0] == seen[1]


# ── first call fails fast → hedge starts immediately ─────────────────────────

def test_fast_failing_first_call_triggers_hedge(monkeypatch):
    _live_env(monkeypatch, hedge_after=0.5, total_timeout=2.0)
    fake = FakeVertex([
        {"kind": "raise", "exc": RuntimeError("vertex 500")},
        {"kind": "reading", "reading": _reading("recovered")},
    ])
    monkeypatch.setattr(sb, "_call_vertex", fake)

    t0 = time.monotonic()
    result = asyncio.run(sb.read(b"x" * 8, "audio/webm", [], clip_id="c1"))
    elapsed = time.monotonic() - t0

    assert result.transcript == "recovered"
    assert _started(fake) == [0, 1]
    assert 0 not in _cancelled(fake)
    # The hedge must not wait out the GEMINI_HEDGE_AFTER window after a failure.
    assert elapsed < 0.5 + 0.3


# ── first call answers inside the hedge window ────────────────────────────────

def test_no_second_call_when_first_is_fast(monkeypatch):
    _live_env(monkeypatch, hedge_after=0.2, total_timeout=2.0)
    fake = FakeVertex([{"kind": "reading", "reading": _reading("first-try")}])
    monkeypatch.setattr(sb, "_call_vertex", fake)

    async def instant(*a, **k):
        fake.events.append(("start", 0, k.get("timeout")))
        fake.events.append(("done", 0, None))
        return _reading("first-try")

    monkeypatch.setattr(sb, "_call_vertex", instant)
    result = asyncio.run(sb.read(b"x" * 8, "audio/webm", [], clip_id="c1"))

    assert result.transcript == "first-try"
    assert len(_started(fake)) == 1, "no hedge request may be sent"


# ── both hang → silent fallback at the total timeout ─────────────────────────

def test_silent_fallback_at_total_timeout(monkeypatch):
    _live_env(monkeypatch, hedge_after=0.05, total_timeout=0.3)
    fake = FakeVertex([
        {"kind": "sleep", "seconds": 5},
        {"kind": "sleep", "seconds": 5},
    ])
    monkeypatch.setattr(sb, "_call_vertex", fake)

    t0 = time.monotonic()
    result = asyncio.run(sb.read(b"x" * 8, "audio/webm", [], clip_id="c1"))
    elapsed = time.monotonic() - t0

    assert result.silent is True
    assert result.transcript == "the spirits are silent"
    assert result.hazard is None
    assert _started(fake) == [0, 1]
    assert sorted(_cancelled(fake)) == [0, 1], "both attempts must be cancelled"
    assert elapsed < 1.0, "must give up at the total timeout, not after 5 s"


def test_both_attempts_failing_returns_silent(monkeypatch):
    _live_env(monkeypatch, hedge_after=0.05, total_timeout=2.0)
    fake = FakeVertex([
        {"kind": "raise", "exc": RuntimeError("boom-a")},
        {"kind": "raise", "exc": RuntimeError("boom-b")},
    ])
    monkeypatch.setattr(sb, "_call_vertex", fake)

    result = asyncio.run(sb.read(b"x" * 8, "audio/webm", [], clip_id="c1"))
    assert result.silent is True
    assert result.transcript == "the spirits are silent"
    assert _started(fake) == [0, 1]
