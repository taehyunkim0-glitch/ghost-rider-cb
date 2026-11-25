"""
Property-based and example tests for server/hub.py.

Invariants under test
─────────────────────
1. Sender exclusion: targets(channel, exclude=sender) never includes the sender.
2. Coverage: every other joined rider on the channel is in targets(channel, exclude=sender).
3. Languages: languages(channel) returns exactly the set of langs of joined riders.
4. Leave: after a rider leaves, they appear in neither targets nor languages.
5. Multi-channel isolation: riders on different channels do not appear in each other's targets.
"""
import pytest
from hypothesis import given, settings, assume
from hypothesis import strategies as st

from server.hub import Hub

# ── strategies ────────────────────────────────────────────────────────────────

rider_ids = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=12)
handles = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
                  min_size=2, max_size=16)
langs = st.sampled_from(["en", "es", "fr", "pl", "ar", "zh", "hi", "pt"])
channels = st.sampled_from(["13", "19", "9", "17", "21"])


# ── example tests ─────────────────────────────────────────────────────────────

def test_join_and_targets():
    hub = Hub()
    hub.join("ch1", "rider_A", "Alpha", "en")
    hub.join("ch1", "rider_B", "Bravo", "fr")
    hub.join("ch1", "rider_C", "Charlie", "de")
    targets = hub.targets("ch1", exclude="rider_A")
    assert "rider_A" not in targets
    assert "rider_B" in targets
    assert "rider_C" in targets


def test_targets_empty_channel():
    hub = Hub()
    assert hub.targets("empty", exclude="nobody") == {}


def test_single_rider_has_no_targets():
    hub = Hub()
    hub.join("ch1", "solo", "Solo", "en")
    assert hub.targets("ch1", exclude="solo") == {}


def test_leave_removes_rider():
    hub = Hub()
    hub.join("ch1", "rider_A", "Alpha", "en")
    hub.join("ch1", "rider_B", "Bravo", "fr")
    hub.leave("ch1", "rider_A")
    targets = hub.targets("ch1", exclude="rider_B")
    assert "rider_A" not in targets


def test_leave_nonexistent_is_silent():
    hub = Hub()
    hub.leave("ch1", "ghost")  # should not raise


def test_languages_single_rider():
    hub = Hub()
    hub.join("ch1", "rider_A", "Alpha", "es")
    assert hub.languages("ch1") == {"es"}


def test_languages_multiple_riders():
    hub = Hub()
    hub.join("ch1", "rider_A", "Alpha", "en")
    hub.join("ch1", "rider_B", "Bravo", "fr")
    hub.join("ch1", "rider_C", "Charlie", "en")  # duplicate lang
    assert hub.languages("ch1") == {"en", "fr"}


def test_languages_empty_channel():
    hub = Hub()
    assert hub.languages("ch_x") == set()


def test_listener_count():
    hub = Hub()
    hub.join("ch1", "rider_A", "Alpha", "en")
    hub.join("ch1", "rider_B", "Bravo", "fr")
    assert hub.listener_count("ch1") == 2
    hub.leave("ch1", "rider_A")
    assert hub.listener_count("ch1") == 1


def test_channel_isolation():
    hub = Hub()
    hub.join("ch1", "rider_A", "Alpha", "en")
    hub.join("ch2", "rider_B", "Bravo", "fr")
    # rider_B is on ch2, should not appear in ch1 targets
    assert "rider_B" not in hub.targets("ch1", exclude="rider_A")
    assert "rider_A" not in hub.targets("ch2", exclude="rider_B")


def test_rejoin_updates_handle_and_lang():
    """A rider rejoining with new details should overwrite the old entry."""
    hub = Hub()
    hub.join("ch1", "rider_A", "Alpha", "en")
    hub.join("ch1", "rider_A", "Alpha2", "fr")
    riders = hub.targets("ch1", exclude="nobody")
    assert riders["rider_A"].handle == "Alpha2"
    assert riders["rider_A"].lang == "fr"
    # Only one entry per rider
    assert hub.listener_count("ch1") == 1


def test_targets_returns_rider_info():
    """targets() values must carry handle and lang so the hub is self-contained."""
    hub = Hub()
    hub.join("ch1", "rider_A", "Alpha", "en")
    hub.join("ch1", "rider_B", "Bravo", "fr")
    targets = hub.targets("ch1", exclude="rider_A")
    rider_b = targets["rider_B"]
    assert rider_b.handle == "Bravo"
    assert rider_b.lang == "fr"


# ── property: sender exclusion ────────────────────────────────────────────────

@given(
    channel=channels,
    sender_id=rider_ids,
    sender_handle=handles,
    sender_lang=langs,
    other_riders=st.lists(
        st.tuples(rider_ids, handles, langs),
        min_size=0,
        max_size=10,
    ),
)
@settings(max_examples=300)
def test_sender_never_in_targets(channel, sender_id, sender_handle, sender_lang, other_riders):
    """The sender must never appear in targets(channel, exclude=sender)."""
    hub = Hub()
    hub.join(channel, sender_id, sender_handle, sender_lang)
    for rid, rhandle, rlang in other_riders:
        if rid != sender_id:
            hub.join(channel, rid, rhandle, rlang)
    targets = hub.targets(channel, exclude=sender_id)
    assert sender_id not in targets


@given(
    channel=channels,
    sender_id=rider_ids,
    sender_handle=handles,
    sender_lang=langs,
    other_riders=st.lists(
        st.tuples(rider_ids, handles, langs),
        min_size=1,
        max_size=10,
    ),
)
@settings(max_examples=300)
def test_all_others_in_targets(channel, sender_id, sender_handle, sender_lang, other_riders):
    """Every rider who joined (and is not the sender) must appear in targets."""
    hub = Hub()
    hub.join(channel, sender_id, sender_handle, sender_lang)
    # collect distinct other rider ids
    others = {rid for rid, _, _ in other_riders if rid != sender_id}
    for rid, rhandle, rlang in other_riders:
        if rid != sender_id:
            hub.join(channel, rid, rhandle, rlang)
    targets = hub.targets(channel, exclude=sender_id)
    for rid in others:
        assert rid in targets


@given(
    channel=channels,
    riders=st.lists(
        st.tuples(rider_ids, handles, langs),
        min_size=1,
        max_size=15,
    ),
)
@settings(max_examples=200)
def test_languages_matches_joined_riders(channel, riders):
    """languages(channel) is exactly the set of langs of currently joined riders."""
    hub = Hub()
    expected_by_id: dict[str, str] = {}
    for rid, rhandle, rlang in riders:
        hub.join(channel, rid, rhandle, rlang)
        expected_by_id[rid] = rlang  # last join wins for duplicate ids
    expected_langs = set(expected_by_id.values())
    assert hub.languages(channel) == expected_langs


@given(
    ch1=channels,
    ch2=channels,
    rider_a=rider_ids,
    rider_b=rider_ids,
    handle_a=handles,
    handle_b=handles,
    lang_a=langs,
    lang_b=langs,
)
@settings(max_examples=200)
def test_channel_isolation_property(ch1, ch2, rider_a, rider_b, handle_a, handle_b, lang_a, lang_b):
    """Riders on different channels never appear in each other's targets."""
    assume(ch1 != ch2)
    assume(rider_a != rider_b)
    hub = Hub()
    hub.join(ch1, rider_a, handle_a, lang_a)
    hub.join(ch2, rider_b, handle_b, lang_b)
    assert rider_b not in hub.targets(ch1, exclude=rider_a)
    assert rider_a not in hub.targets(ch2, exclude=rider_b)
