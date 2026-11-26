"""
Integration tests for server/app.py and server/store.py.

Coverage
────────
1. Upload validation: too short, too large, bad MIME type → 400 with reason.
2. Valid upload → 201, clip metadata in response.
3. Sender exclusion: the uploading rider does NOT receive the clip event over WS.
4. Other riders DO receive the clip event.
5. Reading event: after a clip is uploaded the Spirit Box stub fires and all riders
   (including the sender) receive a `reading` event.
6. Ghost event: a stub reading with a hazard triggers a `ghost` event on the channel.
7. GET /clips/<id> serves the audio back.
8. GET /clips/<unknown> → 404.

WebSocket delivery tests (sender exclusion, reading, ghost) use threads with a
Queue so we can wait for specific events without blocking the test runner forever.
"""
from __future__ import annotations

import json
import queue
import threading
import uuid
from typing import Optional

import pytest
from fastapi.testclient import TestClient

import server.app as app_module
from server.app import app
from server.ghosts import GhostBook
from server.hub import Hub
from server.store import ClipStore


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_state(tmp_path, monkeypatch):
    """
    Replace shared mutable state with fresh instances for every test and
    redirect clip storage to a temp directory so tests are hermetic.
    """
    new_store = ClipStore(clips_dir=tmp_path / "clips")
    new_hub = Hub()
    new_ghost_book = GhostBook()

    monkeypatch.setattr(app_module, "store", new_store)
    monkeypatch.setattr(app_module, "hub", new_hub)
    monkeypatch.setattr(app_module, "ghost_book", new_ghost_book)
    monkeypatch.setattr(app_module, "_sockets", {})

    # Always use the offline stub — no live AI credentials needed
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("SPIRIT_STUB_SCRIPT", raising=False)

    # The shared Spirit Box HTTP client binds to the event loop that uses it;
    # each test gets a new TestClient loop, so start clean.
    from server import spirit_box
    spirit_box._shared_client = None

WEBM_MIME = "audio/webm"
TINY_AUDIO = b"\x00" * 600   # small but above size limits; duration_ms gates acceptance
VALID_DURATION = 1000         # ms


def _upload(client: TestClient, audio=TINY_AUDIO, mime=WEBM_MIME,
            duration_ms=VALID_DURATION, channel="13", rider_id=None,
            handle="Ghost", lat=None, lon=None):
    if rider_id is None:
        rider_id = str(uuid.uuid4())
    data = {
        "channel": channel,
        "rider_id": rider_id,
        "handle": handle,
        "duration_ms": str(duration_ms),
    }
    if lat is not None:
        data["lat"] = str(lat)
    if lon is not None:
        data["lon"] = str(lon)
    return client.post(
        "/api/clips",
        data=data,
        files={"audio": ("clip.webm", audio, mime)},
    )


class _WsReader:
    """
    Reads WebSocket messages in a background thread and places them on a Queue
    so the test thread can call .get(event, timeout=N) without blocking forever.
    """

    def __init__(self, ws) -> None:
        self._ws = ws
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            while True:
                text = self._ws.receive_text()
                self._q.put(json.loads(text))
        except Exception:
            self._q.put(None)  # sentinel

    def get(self, event: Optional[str] = None, timeout: float = 2.0) -> Optional[dict]:
        """
        Wait up to *timeout* seconds for a message (optionally matching *event*).
        Returns the message dict or None on timeout / disconnect.
        """
        deadline = timeout
        step = 0.05
        buf: list[dict] = []
        while deadline > 0:
            try:
                msg = self._q.get(timeout=step)
                if msg is None:
                    return None
                if event is None or msg.get("event") == event:
                    # Put unmatched messages back for later gets
                    for m in buf:
                        self._q.put(m)
                    return msg
                buf.append(msg)
            except queue.Empty:
                pass
            deadline -= step
        # Timed out — put buffered messages back
        for m in buf:
            self._q.put(m)
        return None

    def drain(self, n: int, timeout: float = 1.0) -> list[dict]:
        """Collect up to n messages (ignoring event type)."""
        result = []
        for _ in range(n):
            msg = self.get(timeout=timeout)
            if msg is None:
                break
            result.append(msg)
        return result


# ── Upload validation ─────────────────────────────────────────────────────────

def test_upload_valid_returns_201():
    with TestClient(app) as client:
        resp = _upload(client)
    assert resp.status_code == 201
    body = resp.json()
    assert "id" in body
    assert body["url"].startswith("/clips/")


def test_upload_too_short_returns_400():
    with TestClient(app) as client:
        resp = _upload(client, duration_ms=300)
    assert resp.status_code == 400
    assert "short" in resp.json()["detail"].lower()


def test_upload_too_large_returns_400():
    big_audio = b"\x00" * (2 * 1024 * 1024 + 1)
    with TestClient(app) as client:
        resp = _upload(client, audio=big_audio, duration_ms=5000)
    assert resp.status_code == 400
    assert "large" in resp.json()["detail"].lower()


def test_upload_bad_mime_returns_400():
    with TestClient(app) as client:
        resp = _upload(client, mime="text/plain", duration_ms=1000)
    assert resp.status_code == 400
    assert "unsupported" in resp.json()["detail"].lower()


def test_upload_empty_audio_returns_400():
    """Zero-byte audio must be rejected (empty audio guard)."""
    with TestClient(app) as client:
        resp = _upload(client, audio=b"", duration_ms=1000)
    assert resp.status_code == 400
    assert "empty" in resp.json()["detail"].lower()


def test_upload_minimum_valid_duration():
    """Exactly 400 ms must be accepted (boundary)."""
    with TestClient(app) as client:
        resp = _upload(client, duration_ms=400)
    assert resp.status_code == 201


def test_upload_stores_clip_accessible_via_get():
    with TestClient(app) as client:
        post = _upload(client)
        clip_id = post.json()["id"]
        get = client.get(f"/clips/{clip_id}")
    assert get.status_code == 200


def test_get_unknown_clip_returns_404():
    with TestClient(app) as client:
        resp = client.get("/clips/nonexistent-id")
    assert resp.status_code == 404


# ── WebSocket: hello and ghosts-on-join ──────────────────────────────────────

def test_websocket_hello():
    with TestClient(app) as client:
        with client.websocket_connect("/ws?channel=13&handle=Ghost&lang=en") as ws:
            msg = json.loads(ws.receive_text())
            assert msg["event"] == "hello"
            assert "rider_id" in msg
            assert msg["listeners"] == 1


def test_websocket_ghosts_on_join():
    with TestClient(app) as client:
        with client.websocket_connect("/ws?channel=13&handle=Ghost&lang=en") as ws:
            ws.receive_text()  # hello
            msg = json.loads(ws.receive_text())
            assert msg["event"] == "ghosts"
            assert "list" in msg


def test_websocket_presence_on_second_join():
    with TestClient(app) as client:
        with client.websocket_connect("/ws?channel=13&handle=A&lang=en") as ws1:
            reader1 = _WsReader(ws1)
            reader1.get("hello")    # hello for rider A
            reader1.get("ghosts")   # ghosts for rider A
            reader1.get("presence") # presence for rider A (count=1)

            with client.websocket_connect("/ws?channel=13&handle=B&lang=en") as ws2:
                reader2 = _WsReader(ws2)
                reader2.get("hello")    # hello for rider B
                reader2.get("ghosts")   # ghosts for rider B
                # Both riders get presence with count=2
                presence_b = reader2.get("presence", timeout=2.0)
                assert presence_b is not None
                assert presence_b["listeners"] == 2

                presence_a = reader1.get("presence", timeout=2.0)
                assert presence_a is not None
                assert presence_a["listeners"] == 2


# ── Sender exclusion and clip broadcast ──────────────────────────────────────

def test_sender_does_not_receive_own_clip():
    """
    The sender must NOT get the clip event over WebSocket (Requirement 3.2).
    """
    with TestClient(app) as client:
        with client.websocket_connect("/ws?channel=13&handle=Sender&lang=en") as sender_ws:
            reader = _WsReader(sender_ws)
            hello = reader.get("hello")
            reader.get("ghosts")
            reader.get("presence")

            sender_rider_id = hello["rider_id"]

            # Upload as the sender
            _upload(client, channel="13", rider_id=sender_rider_id, handle="Sender")

            # Allow time for background task to run then drain any pending messages
            # We expect a reading event but NOT a clip event for the sender
            received: list[dict] = []
            # Collect up to 5 messages with a 1 s window
            for _ in range(5):
                msg = reader.get(timeout=0.3)
                if msg is None:
                    break
                received.append(msg)

            clip_events = [m for m in received if m.get("event") == "clip"]
            assert clip_events == [], (
                f"Sender received their own clip event: {[m['event'] for m in received]}"
            )


def test_other_rider_receives_clip():
    """
    A rider on the same channel must receive the clip event (Requirement 2.3).
    """
    with TestClient(app) as client:
        with client.websocket_connect("/ws?channel=13&handle=Listener&lang=en") as listener_ws:
            reader = _WsReader(listener_ws)
            reader.get("hello")
            reader.get("ghosts")
            reader.get("presence")

            sender_id = str(uuid.uuid4())
            _upload(client, channel="13", rider_id=sender_id, handle="Sender")

            # Listener must receive the clip event
            clip_msg = reader.get("clip", timeout=2.0)
            assert clip_msg is not None, "Listener never received clip event"
            assert clip_msg["clip"]["rider_id"] == sender_id
            assert "url" in clip_msg


# ── Reading event (Spirit Box stub) ──────────────────────────────────────────

def test_reading_event_delivered_after_upload():
    """
    After upload the background task broadcasts a `reading` to all riders
    (including the sender) via the offline stub.
    """
    with TestClient(app) as client:
        with client.websocket_connect("/ws?channel=13&handle=Rider&lang=en") as ws:
            reader = _WsReader(ws)
            hello = reader.get("hello")
            reader.get("ghosts")
            reader.get("presence")

            rider_id = hello["rider_id"]
            _upload(client, channel="13", rider_id=rider_id, handle="Rider")

            reading = reader.get("reading", timeout=3.0)
            assert reading is not None, "No reading event received"
            assert reading["transcript"] == "(offline)"
            assert "lang" in reading


def test_reading_event_with_hazard_triggers_ghost(monkeypatch):
    """
    A patched Spirit Box that returns a hazard must cause a `ghost` event.
    """
    from server import spirit_box
    from server.spirit_box import SpiritReading, Hazard

    async def _fake_read(audio_bytes, mime, target_langs, clip_id=""):
        return SpiritReading(
            clip_id=clip_id,
            transcript="black ice on main street",
            lang="en",
            translations={},
            hazard=Hazard(type="ice", severity=2, summary="Black ice", cleared=False),
            silent=False,
        )

    monkeypatch.setattr(spirit_box, "read", _fake_read)
    monkeypatch.setattr(app_module, "spirit_read", _fake_read)

    with TestClient(app) as client:
        with client.websocket_connect("/ws?channel=13&handle=Rider&lang=en") as ws:
            reader = _WsReader(ws)
            hello = reader.get("hello")
            reader.get("ghosts")
            reader.get("presence")

            rider_id = hello["rider_id"]
            _upload(client, channel="13", rider_id=rider_id,
                    handle="Rider", lat=51.5, lon=-0.1)

            ghost_msg = reader.get("ghost", timeout=3.0)
            assert ghost_msg is not None, "No ghost event received"
            assert ghost_msg["ghost"]["type"] == "ice"
            assert ghost_msg["ghost"]["severity"] == 2


# ── Location rounding ─────────────────────────────────────────────────────────

def test_location_rounded_to_4_decimal_places():
    """Requirement 7.3: lat/lon stored to 4 d.p. (~11 m)."""
    with TestClient(app) as client:
        resp = _upload(client, lat=51.123456789, lon=-0.987654321)
    assert resp.status_code == 201
    clip_id = resp.json()["id"]
    meta = app_module.store.get_meta(clip_id)
    assert meta is not None
    assert meta.lat == round(51.123456789, 4)
    assert meta.lon == round(-0.987654321, 4)


# ── Bug-fix regression: translation coverage (Requirement 4.1) ───────────────

def test_english_included_in_target_langs_when_ko_rider_speaks(monkeypatch):
    """
    Regression for Bug 1: when a Korean-speaking rider posts a clip on a channel
    that also has an English-speaking rider, the Spirit Box must receive "en" in
    target_langs so the English rider gets a translated reading rather than the
    raw Korean transcript.

    Before the fix, app.py built target_langs = list(hub.languages(channel) - {"en"}),
    which silently dropped English and left English-speaking riders with the
    untranslated source text.

    The fix: pass the full hub.languages(channel) set, no subtraction.
    """
    from server import spirit_box as spirit_box_module

    captured: list[list[str]] = []

    async def _capture_read(audio_bytes, mime, target_langs, clip_id=""):
        captured.append(list(target_langs))
        return spirit_box_module.SpiritReading(
            clip_id=clip_id,
            transcript="안녕하세요",
            lang="ko",
            translations={"en": "Hello everyone"},
            hazard=None,
            silent=False,
        )

    monkeypatch.setattr(spirit_box_module, "read", _capture_read)
    monkeypatch.setattr(app_module, "spirit_read", _capture_read)

    with TestClient(app) as client:
        # English-speaking listener joins first
        with client.websocket_connect("/ws?channel=42&handle=Bob&lang=en") as ws_en:
            reader_en = _WsReader(ws_en)
            reader_en.get("hello")
            reader_en.get("ghosts")
            reader_en.get("presence")

            # Korean-speaking sender joins and uploads
            with client.websocket_connect("/ws?channel=42&handle=Kimchi&lang=ko") as ws_ko:
                hello_ko = json.loads(ws_ko.receive_text())
                ws_ko.receive_text()  # ghosts
                ws_ko.receive_text()  # presence

                sender_id = hello_ko["rider_id"]
                _upload(client, channel="42", rider_id=sender_id, handle="Kimchi")

                # Wait for the reading to arrive so the background task has run
                reading = reader_en.get("reading", timeout=3.0)

    assert captured, "Spirit Box read() was never called"
    langs_passed = captured[0]
    assert "en" in langs_passed, (
        f"'en' was not in target_langs passed to Spirit Box: {langs_passed!r}. "
        "English-speaking riders would have received the raw Korean transcript."
    )
    assert "ko" in langs_passed, (
        f"'ko' was not in target_langs: {langs_passed!r}"
    )


# ── Event-loop responsiveness during Spirit Box enrichment ───────────────────

def test_static_get_not_blocked_by_slow_spirit_box(monkeypatch):
    """
    Regression test: the Spirit Box token fetch (google-auth's requests-based
    transport) used to run directly on the asyncio event loop, stalling every
    concurrent request for the duration of the blocking HTTP round-trip
    (~0.98 s measured on the live server).

    We monkeypatch _get_bearer_token — the same synchronous function that
    _call_vertex calls — with a function that blocks for 0.5 s, matching the
    real token-mint/refresh latency.  We then upload a clip (which schedules
    the enrichment task) and immediately fire GETs from a concurrent thread
    while the loop would have been held.

    With the old code the loop is blocked the entire time, so concurrent GETs
    wait >= 0.4 s.  With the fix the token fetch runs in asyncio.to_thread and
    the loop is free, so concurrent GETs complete in a few milliseconds.
    """
    import time as _time
    import threading
    import httpx
    from server import spirit_box

    # Activate the real Vertex path so the token-fetch code is exercised.
    monkeypatch.setenv("GCP_PROJECT", "fake-project")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "unused-in-test")

    # Blocking call that mimics a slow google-auth requests.Session.send().
    def _slow_token() -> str:
        _time.sleep(0.5)
        return "fake-token"

    monkeypatch.setattr(spirit_box, "_get_bearer_token", _slow_token)

    # Fail the outgoing HTTP request quickly so we don't depend on a network.
    async def _fast_fail_post(self, *args, **kwargs):
        raise httpx.ConnectError("network disabled in test")

    monkeypatch.setattr(httpx.AsyncClient, "post", _fast_fail_post)

    max_elapsed = 0.0
    stop_polling = threading.Event()

    def _poll_static(client):
        """Fire GET /style.css as fast as possible from a background thread."""
        nonlocal max_elapsed
        while not stop_polling.is_set():
            t = _time.perf_counter()
            client.get("/style.css")
            elapsed = _time.perf_counter() - t
            if elapsed > max_elapsed:
                max_elapsed = elapsed
            _time.sleep(0.02)

    with TestClient(app) as client:
        poller = threading.Thread(target=_poll_static, args=(client,), daemon=True)
        poller.start()

        # Let the poller establish a baseline (a few fast GETs).
        _time.sleep(0.15)

        # Upload a clip — the enrichment task is scheduled on the event loop
        # and immediately enters _slow_token() with the blocking sleep.
        resp = _upload(client)
        assert resp.status_code == 201

        # Watch for 0.65 s: if the loop is blocked the GETs stall; if the
        # token fetch runs off-loop in asyncio.to_thread they stay fast.
        _time.sleep(0.65)
        stop_polling.set()
        poller.join(timeout=3.0)

    # With the event loop blocked, max latency would be >= ~0.4 s.
    # With asyncio.to_thread, GETs complete in < 0.1 s even on slow CI.
    assert max_elapsed < 0.2, (
        f"Concurrent GET /style.css took {max_elapsed:.3f}s while Spirit Box "
        "enrichment was running — event loop appears to have been blocked. "
        "Ensure _get_bearer_token() is called via asyncio.to_thread()."
    )
