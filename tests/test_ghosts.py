"""
Property-based tests for server/ghosts.py.

Invariants under test
─────────────────────
1. Merge radius: after any sequence of reports of the same type within 150 m of an
   existing live ghost, there is never more than one live ghost of that type at that
   location cluster.
2. No duplicate: reporting the same type at the same point twice never creates two
   live ghosts within 150 m of each other.
3. Expiry monotonicity: a ghost is never live after its expires_at.
4. Opacity: always in [0.0, 1.0]; non-increasing as time advances.
5. Clear rules: a single "cleared" removes a ghost whose confirmations < 3; two
   independent clears (different rider_ids) are required when confirmations >= 3.
"""
import math
from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given, settings, assume
from hypothesis import strategies as st

from server.ghosts import GhostBook, HAZARD_LIFETIMES, haversine

# ── helpers ──────────────────────────────────────────────────────────────────

EPOCH = datetime(2024, 1, 1, tzinfo=timezone.utc)

HAZARD_TYPES = list(HAZARD_LIFETIMES.keys())

def ts(offset_minutes: float) -> datetime:
    return EPOCH + timedelta(minutes=offset_minutes)


# ── unit: haversine ───────────────────────────────────────────────────────────

def test_haversine_same_point():
    assert haversine(51.5, -0.1, 51.5, -0.1) == pytest.approx(0.0, abs=1e-6)


def test_haversine_known_distance():
    # London to Paris is roughly 341 km
    d = haversine(51.5074, -0.1278, 48.8566, 2.3522)
    assert 330_000 < d < 350_000


# ── unit: lifetimes ───────────────────────────────────────────────────────────

def test_all_hazard_types_have_lifetimes():
    for ht in ["ice", "flood", "closed_entrance", "police_check",
               "crash", "road_work", "dangerous_dog", "other"]:
        assert ht in HAZARD_LIFETIMES
        assert HAZARD_LIFETIMES[ht] > 0


def test_ice_outlasts_police_check():
    assert HAZARD_LIFETIMES["ice"] > HAZARD_LIFETIMES["police_check"]


# ── unit: basic report and expire ────────────────────────────────────────────

def test_report_creates_ghost():
    book = GhostBook()
    ghost, action = book.report("ice", 2, "Black ice on bridge", 51.5, -0.1, ts(0))
    assert action == "created"
    assert ghost.type == "ice"
    assert len(book.live(ts(0))) == 1


def test_ghost_expires_after_lifetime():
    book = GhostBook()
    ghost, _ = book.report("police_check", 1, "Checkpoint", 51.5, -0.1, ts(0))
    lifetime = HAZARD_LIFETIMES["police_check"]
    # still alive just before expiry
    assert len(book.live(ts(lifetime - 1))) == 1
    # gone at or after expiry
    assert len(book.live(ts(lifetime + 1))) == 0


def test_expire_returns_gone_ghosts():
    book = GhostBook()
    book.report("crash", 2, "Crash", 51.5, -0.1, ts(0))
    lifetime = HAZARD_LIFETIMES["crash"]
    gone = book.expire(ts(lifetime + 1))
    assert len(gone) == 1
    assert len(book.live(ts(lifetime + 1))) == 0


# ── unit: merge ──────────────────────────────────────────────────────────────

def test_nearby_same_type_merges():
    book = GhostBook()
    book.report("ice", 2, "Ice", 51.5000, -0.1000, ts(0))
    # 100 m north — well within 150 m merge radius
    ghost2, action = book.report("ice", 2, "More ice", 51.5009, -0.1000, ts(5))
    assert action == "merged"
    assert len(book.live(ts(5))) == 1
    assert ghost2.confirmations == 2


def test_far_same_type_does_not_merge():
    book = GhostBook()
    book.report("ice", 2, "Ice south", 51.4000, -0.1000, ts(0))
    # ~1 km away
    _, action = book.report("ice", 2, "Ice north", 51.4100, -0.1000, ts(5))
    assert action == "created"
    assert len(book.live(ts(5))) == 2


def test_different_type_nearby_does_not_merge():
    book = GhostBook()
    book.report("ice", 2, "Ice", 51.5000, -0.1000, ts(0))
    _, action = book.report("flood", 2, "Flood", 51.5001, -0.1001, ts(5))
    assert action == "created"
    assert len(book.live(ts(5))) == 2


def test_merge_refreshes_lifetime():
    book = GhostBook()
    ghost1, _ = book.report("ice", 2, "Ice", 51.5000, -0.1000, ts(0))
    original_expires = ghost1.expires_at
    lifetime = HAZARD_LIFETIMES["ice"]
    # report again at t=10; expiry should reset to t=10+lifetime
    ghost2, action = book.report("ice", 2, "More ice", 51.5001, -0.1000, ts(10))
    assert action == "merged"
    assert ghost2.expires_at > original_expires
    expected = ts(10) + timedelta(minutes=lifetime)
    assert ghost2.expires_at == expected


# ── unit: clear rules ────────────────────────────────────────────────────────

def test_single_clear_removes_low_confirmation_ghost():
    book = GhostBook()
    book.report("crash", 2, "Crash", 51.5, -0.1, ts(0))
    removed = book.clear(51.5, -0.1, "rider_A", ts(1))
    assert removed is not None
    assert len(book.live(ts(1))) == 0


def test_single_clear_insufficient_for_high_confirmation_ghost():
    book = GhostBook()
    # Build up 3 confirmations via merges
    book.report("ice", 2, "Ice", 51.5000, -0.1000, ts(0))
    book.report("ice", 2, "Ice", 51.5001, -0.1000, ts(1))
    book.report("ice", 2, "Ice", 51.5002, -0.1000, ts(2))
    assert book.live(ts(2))[0].confirmations == 3
    # First clear — should not remove
    removed = book.clear(51.5001, -0.1000, "rider_A", ts(3))
    assert removed is None
    assert len(book.live(ts(3))) == 1


def test_two_clears_remove_high_confirmation_ghost():
    book = GhostBook()
    book.report("ice", 2, "Ice", 51.5000, -0.1000, ts(0))
    book.report("ice", 2, "Ice", 51.5001, -0.1000, ts(1))
    book.report("ice", 2, "Ice", 51.5002, -0.1000, ts(2))
    book.clear(51.5001, -0.1000, "rider_A", ts(3))
    removed = book.clear(51.5001, -0.1000, "rider_B", ts(4))
    assert removed is not None
    assert len(book.live(ts(4))) == 0


def test_same_rider_clear_does_not_count_twice():
    book = GhostBook()
    book.report("ice", 2, "Ice", 51.5000, -0.1000, ts(0))
    book.report("ice", 2, "Ice", 51.5001, -0.1000, ts(1))
    book.report("ice", 2, "Ice", 51.5002, -0.1000, ts(2))
    book.clear(51.5001, -0.1000, "rider_A", ts(3))
    # Same rider clears again — still not enough
    removed = book.clear(51.5001, -0.1000, "rider_A", ts(4))
    assert removed is None
    assert len(book.live(ts(4))) == 1


def test_clear_outside_merge_radius_does_nothing():
    book = GhostBook()
    book.report("crash", 2, "Crash", 51.5, -0.1, ts(0))
    removed = book.clear(52.0, -0.1, "rider_A", ts(1))  # ~55 km away
    assert removed is None
    assert len(book.live(ts(1))) == 1


# ── unit: opacity ────────────────────────────────────────────────────────────

def test_opacity_at_creation_is_one():
    book = GhostBook()
    ghost, _ = book.report("ice", 2, "Ice", 51.5, -0.1, ts(0))
    assert book.opacity(ghost, ts(0)) == pytest.approx(1.0)


def test_opacity_at_expiry_is_zero():
    book = GhostBook()
    ghost, _ = book.report("ice", 2, "Ice", 51.5, -0.1, ts(0))
    lifetime = HAZARD_LIFETIMES["ice"]
    assert book.opacity(ghost, ts(lifetime)) == pytest.approx(0.0, abs=1e-9)


def test_opacity_between_zero_and_one():
    book = GhostBook()
    ghost, _ = book.report("ice", 2, "Ice", 51.5, -0.1, ts(0))
    lifetime = HAZARD_LIFETIMES["ice"]
    op = book.opacity(ghost, ts(lifetime / 2))
    assert 0.0 <= op <= 1.0


# ── property: opacity non-increasing ────────────────────────────────────────

@given(
    t1=st.floats(min_value=0, max_value=200),
    t2=st.floats(min_value=0, max_value=200),
    htype=st.sampled_from(HAZARD_TYPES),
)
@settings(max_examples=200)
def test_opacity_non_increasing(t1, t2, htype):
    """opacity(t1) >= opacity(t2) whenever t1 <= t2."""
    assume(t1 <= t2)
    book = GhostBook()
    ghost, _ = book.report(htype, 1, "test", 51.5, -0.1, ts(0))
    op1 = book.opacity(ghost, ts(t1))
    op2 = book.opacity(ghost, ts(t2))
    assert op1 >= op2 - 1e-9  # small float tolerance


@given(
    offset=st.floats(min_value=0, max_value=500),
    htype=st.sampled_from(HAZARD_TYPES),
)
@settings(max_examples=200)
def test_opacity_always_in_unit_interval(offset, htype):
    """opacity is always in [0, 1]."""
    book = GhostBook()
    ghost, _ = book.report(htype, 1, "test", 51.5, -0.1, ts(0))
    op = book.opacity(ghost, ts(offset))
    assert 0.0 <= op <= 1.0


# ── property: merge never creates duplicate live ghosts within 150 m ─────────

@given(
    lat=st.floats(min_value=-60, max_value=60),
    lon=st.floats(min_value=-180, max_value=180),
    # offsets in degrees; ~0.001° ≈ 111 m at equator, so 0.001 ≈ 111 m
    dlat=st.floats(min_value=-0.0010, max_value=0.0010),
    dlon=st.floats(min_value=-0.0010, max_value=0.0010),
    htype=st.sampled_from(HAZARD_TYPES),
    n=st.integers(min_value=2, max_value=8),
)
@settings(max_examples=200)
def test_no_duplicate_live_ghosts_within_merge_radius(lat, lon, dlat, dlon, htype, n):
    """
    Reporting the same hazard type n times at positions within 150 m of each other
    must leave at most one live ghost of that type near the original point.
    """
    book = GhostBook()
    for i in range(n):
        book.report(htype, 1, "test", lat + dlat * i, lon + dlon * i, ts(i))

    live = book.live(ts(n))
    # Count how many live ghosts of this type are within 150 m of the first point
    nearby = [
        g for g in live
        if g.type == htype and haversine(lat, lon, g.lat, g.lon) < 150
    ]
    assert len(nearby) <= 1


# ── property: expiry is monotonic ────────────────────────────────────────────

@given(
    htype=st.sampled_from(HAZARD_TYPES),
    extra=st.floats(min_value=0.001, max_value=120),
)
@settings(max_examples=200)
def test_expiry_monotonic(htype, extra):
    """
    If a ghost is gone at time T, it must also be gone at T + extra.
    """
    book = GhostBook()
    book.report(htype, 1, "test", 51.5, -0.1, ts(0))
    lifetime = HAZARD_LIFETIMES[htype]
    t_expired = ts(lifetime + 0.001)
    t_later = ts(lifetime + 0.001 + extra)
    assert len(book.live(t_expired)) == 0
    assert len(book.live(t_later)) == 0


# ── property: sender exclusion (clear finds closest ghost) ───────────────────

@given(
    htype=st.sampled_from(HAZARD_TYPES),
    confirmations=st.integers(min_value=1, max_value=2),
)
@settings(max_examples=100)
def test_single_clear_sufficient_when_confirmations_lt3(htype, confirmations):
    """One clear always removes a ghost with < 3 confirmations."""
    book = GhostBook()
    lat, lon = 51.5, -0.1
    for i in range(confirmations):
        book.report(htype, 1, "test", lat + i * 0.0001, lon, ts(i))
    assume(book.live(ts(confirmations))[0].confirmations < 3)
    removed = book.clear(lat, lon, "rider_X", ts(confirmations + 1))
    assert removed is not None
    assert len(book.live(ts(confirmations + 1))) == 0
