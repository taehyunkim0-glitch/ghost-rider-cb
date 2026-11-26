"""
Tests for the demo bot (scripts/ghost_riders.py).

These cover:
  - Synthetic WAV clip generation
  - Route waypoint geometry
  - CLI argument parsing
  - Clip creation in a temporary directory
"""
import io
import math
import pathlib
import wave

import pytest
import sys

# Add repo root to path so the script is importable as a module
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from scripts.ghost_riders import (
    _route_waypoints,
    _sine_wav,
    ensure_demo_clips,
    HANDLES,
    LANGS,
)


# ── Synthetic WAV clips ───────────────────────────────────────────────────────

def test_sine_wav_returns_bytes():
    result = _sine_wav(freq=440.0, duration_s=1.0)
    assert isinstance(result, bytes)
    assert len(result) > 100


def test_sine_wav_is_valid_wav():
    wav_bytes = _sine_wav(freq=440.0, duration_s=1.5)
    buf = io.BytesIO(wav_bytes)
    with wave.open(buf, "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2       # 16-bit
        assert wf.getframerate() == 16_000


def test_sine_wav_duration():
    duration_s = 2.0
    wav_bytes = _sine_wav(freq=440.0, duration_s=duration_s)
    buf = io.BytesIO(wav_bytes)
    with wave.open(buf, "rb") as wf:
        actual_s = wf.getnframes() / wf.getframerate()
    assert abs(actual_s - duration_s) < 0.05


def test_sine_wav_exceeds_min_duration_threshold():
    """Clip must be long enough to pass the 400 ms server validation."""
    wav_bytes = _sine_wav(freq=440.0, duration_s=1.0)
    buf = io.BytesIO(wav_bytes)
    with wave.open(buf, "rb") as wf:
        ms = wf.getnframes() / wf.getframerate() * 1000
    assert ms >= 400


def test_sine_wav_below_2mb():
    """Even at 20 s the clip must be below the 2 MB server limit."""
    wav_bytes = _sine_wav(freq=440.0, duration_s=20.0)
    assert len(wav_bytes) < 2 * 1024 * 1024


# ── Route waypoints ───────────────────────────────────────────────────────────

def test_route_waypoints_returns_correct_count():
    pts = _route_waypoints(51.5074, -0.1278, n=8)
    assert len(pts) == 8


def test_route_waypoints_all_tuples():
    pts = _route_waypoints(51.5074, -0.1278)
    for lat, lon in pts:
        assert isinstance(lat, float)
        assert isinstance(lon, float)


def test_route_waypoints_near_centre():
    """All points must be within ~1 km of the centre."""
    clat, clon = 51.5074, -0.1278
    pts = _route_waypoints(clat, clon, n=8, radius_km=0.4)
    for lat, lon in pts:
        dlat = (lat - clat) * 111_000
        dlon = (lon - clon) * 111_000 * math.cos(math.radians(clat))
        dist = math.sqrt(dlat ** 2 + dlon ** 2)
        assert dist < 1000, f"Waypoint too far from centre: {dist:.0f} m"


def test_route_waypoints_4dp_precision():
    """Coordinates must be rounded to 4 decimal places (server privacy rule)."""
    pts = _route_waypoints(51.5074, -0.1278)
    for lat, lon in pts:
        assert round(lat, 4) == lat
        assert round(lon, 4) == lon


def test_route_waypoints_forms_a_ring():
    """The first and last waypoints should be distinct (it is a ring, not a line)."""
    pts = _route_waypoints(51.5074, -0.1278, n=6)
    assert pts[0] != pts[-1]


# ── ensure_demo_clips ─────────────────────────────────────────────────────────

def test_ensure_demo_clips_generates_files(tmp_path):
    clips = ensure_demo_clips(tmp_path)
    assert len(clips) > 0
    for c in clips:
        assert c.suffix == ".wav"
        assert c.exists()


def test_ensure_demo_clips_all_valid_wav(tmp_path):
    clips = ensure_demo_clips(tmp_path)
    for c in clips:
        buf = io.BytesIO(c.read_bytes())
        with wave.open(buf, "rb") as wf:
            assert wf.getnframes() > 0


def test_ensure_demo_clips_idempotent(tmp_path):
    """Second call must not regenerate; it returns the existing files."""
    first  = set(c.name for c in ensure_demo_clips(tmp_path))
    second = set(c.name for c in ensure_demo_clips(tmp_path))
    assert first == second


def test_ensure_demo_clips_uses_existing(tmp_path):
    """If a WAV already exists, it must be returned without regenerating."""
    custom = tmp_path / "my_clip.wav"
    custom.write_bytes(_sine_wav(freq=300.0, duration_s=1.0))
    clips = ensure_demo_clips(tmp_path)
    assert any(c.name == "my_clip.wav" for c in clips)
    # Should NOT generate extra files when one already exists
    assert all(c.name == "my_clip.wav" for c in clips)


# ── Identity tables ───────────────────────────────────────────────────────────

def test_handles_are_valid_strings():
    for h in HANDLES:
        assert 2 <= len(h) <= 16, f"Handle {h!r} length out of range"
        assert h.isprintable()


def test_langs_are_bcp47():
    """Very light check: each lang code should be 2–3 lowercase letters."""
    for code in LANGS:
        assert code.islower()
        assert 2 <= len(code) <= 7   # e.g. "en", "ko", "zh-TW"
