"""
Spirit Box: send a voice clip to Gemini via Vertex AI and get back a structured
SpiritReading (transcript, language, translations, optional hazard).

Offline behaviour
─────────────────
When GOOGLE_APPLICATION_CREDENTIALS / GCP_PROJECT are absent the module falls
back to a deterministic stub so the server starts and tests run without any
cloud credentials.

SPIRIT_STUB_SCRIPT env var can point to a JSON file that maps clip_id → canned
SpiritReading dict for demo/test use.  If the clip_id is not in the map, the
default stub reading is returned.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

# ── Hazard types (mirrors ghosts.py for validation) ──────────────────────────
VALID_HAZARD_TYPES = {
    "ice", "flood", "closed_entrance", "police_check",
    "crash", "road_work", "dangerous_dog", "other",
}

# ── Data models ───────────────────────────────────────────────────────────────

@dataclass
class Hazard:
    type: str       # one of VALID_HAZARD_TYPES
    severity: int   # 1–3
    summary: str    # one-line human-readable description
    cleared: bool = False


@dataclass
class SpiritReading:
    clip_id: str
    transcript: str
    lang: str                           # BCP-47 language code
    translations: dict[str, str] = field(default_factory=dict)
    hazard: Optional[Hazard] = None
    # True when the AI was unreachable or timed out
    silent: bool = False


# ── JSON response schema sent to Gemini ──────────────────────────────────────
# Vertex AI responseSchema does not support additionalProperties on objects, so
# we cannot use a free-key dict for translations.  Instead we use an array of
# {lang, text} items and convert back to a dict after parsing.
#
# hazard_type is REQUIRED (never absent, never null) so the model is forced to
# choose "none" explicitly rather than omitting the field — this eliminates the
# "sometimes null" behaviour seen in evaluation.

_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "transcript": {"type": "string"},
        "lang": {"type": "string"},
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "lang": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["lang", "text"],
            },
        },
        # hazard_type is always present; "none" means no hazard.
        # Keeping hazard fields flat (not nested) avoids nullable-object issues
        # with the Vertex schema validator.
        "hazard_type": {
            "type": "string",
            "enum": ["none", "ice", "flood", "closed_entrance",
                     "police_check", "crash", "road_work", "dangerous_dog", "other"],
        },
        "hazard_severity": {"type": "integer"},
        "hazard_summary": {"type": "string"},
        "hazard_cleared": {"type": "boolean"},
    },
    "required": ["transcript", "lang", "translations", "hazard_type",
                 "hazard_severity", "hazard_summary", "hazard_cleared"],
}

_SYSTEM_PROMPT = (
    "You are a road-safety assistant for night-shift delivery riders. "
    "You receive a short voice clip. Return ONLY valid JSON matching the schema.\n\n"
    "FIELDS\n"
    "- transcript: verbatim text of what was said.\n"
    "- lang: BCP-47 code of the spoken language (e.g. 'en', 'pl', 'es').\n"
    "- translations: array of {lang, text} objects — one per requested language.\n"
    "- hazard_type: REQUIRED. Use 'none' for chit-chat or anything that is NOT a "
    "concrete road/route danger. For any real road danger pick the matching type.\n"
    "- hazard_severity: 1 (minor inconvenience) to 3 (immediate danger). Use 1 when "
    "hazard_type is 'none'.\n"
    "- hazard_summary: one plain-English line describing the hazard. Empty string "
    "when hazard_type is 'none'.\n"
    "- hazard_cleared: true only if the rider explicitly says the hazard is gone.\n\n"
    "HAZARD EXAMPLES (any concrete danger on a road or route IS a hazard)\n"
    "- 'the bridge is black ice' → hazard_type=ice, severity=3\n"
    "- 'the underpass is flooded' → hazard_type=flood, severity=3\n"
    "- 'gate at flat 7 is locked' → hazard_type=closed_entrance, severity=1\n"
    "- 'police checkpoint on main road' → hazard_type=police_check, severity=2\n"
    "- 'there is a crash blocking the high street' → hazard_type=crash, severity=3\n"
    "- 'roadworks on the ring road, one lane closed' → hazard_type=road_work, severity=2\n"
    "- 'big dog loose on park lane' → hazard_type=dangerous_dog, severity=2\n"
    "- 'the bridge is clear now' → hazard_type=ice, severity=3, hazard_cleared=true\n"
    "- 'hey guys how is it going tonight' → hazard_type=none\n\n"
    "Do NOT invent hazards. Only classify as a hazard when the rider describes an "
    "actual road/route condition they have observed."
)


# ── Credential handling ───────────────────────────────────────────────────────

def _credentials_available() -> bool:
    """Return True only when both project and credentials env vars are set."""
    return bool(os.environ.get("GCP_PROJECT") and os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"))


# Module-level credential cache.  A single credentials object is reused across
# calls and only refreshed when its token is absent or within 60 s of expiry,
# avoiding the overhead (and the import-path bug) of calling google.auth.default
# on every clip.
_cred_lock = threading.Lock()
_cached_credentials = None  # type: ignore[assignment]


def _get_bearer_token() -> str:
    """Return a valid bearer token, refreshing the cached credentials only when needed."""
    import google.auth
    import google.auth.transport.requests
    import requests as _requests  # noqa: PLC0415 — imported here so it fails loudly if missing

    global _cached_credentials  # noqa: PLW0603

    with _cred_lock:
        if _cached_credentials is None:
            _cached_credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )

        # Refresh when the token is missing or expires within the next 60 seconds.
        needs_refresh = (
            not getattr(_cached_credentials, "token", None)
            or (
                getattr(_cached_credentials, "expiry", None) is not None
                and _cached_credentials.expiry.timestamp() - time.time() < 60
            )
        )
        if needs_refresh:
            transport = google.auth.transport.requests.Request(session=_requests.Session())
            _cached_credentials.refresh(transport)

        return _cached_credentials.token


# ── Endpoint URL construction ─────────────────────────────────────────────────

def _endpoint_url(project: str, location: str, model: str) -> str:
    """
    Build the Vertex AI generateContent URL.

    The 'global' location uses the global host (no region prefix) while every
    other location uses the regional host, e.g. us-central1-aiplatform.googleapis.com.
    """
    if location == "global":
        host = "https://aiplatform.googleapis.com"
    else:
        host = f"https://{location}-aiplatform.googleapis.com"
    return (
        f"{host}/v1/projects/{project}"
        f"/locations/{location}/publishers/google/models/{model}:generateContent"
    )


# ── Offline / stub path ───────────────────────────────────────────────────────

def _stub_reading(clip_id: str) -> SpiritReading:
    """
    Return a canned reading from SPIRIT_STUB_SCRIPT if the clip_id is mapped,
    otherwise return the default offline reading.
    """
    script_path = os.environ.get("SPIRIT_STUB_SCRIPT")
    if script_path:
        try:
            with open(script_path, encoding="utf-8") as fh:
                scripts: dict = json.load(fh)
            if clip_id in scripts:
                entry = scripts[clip_id]
                hazard = None
                if entry.get("hazard"):
                    h = entry["hazard"]
                    hazard = Hazard(
                        type=h["type"],
                        severity=h["severity"],
                        summary=h["summary"],
                        cleared=h.get("cleared", False),
                    )
                return SpiritReading(
                    clip_id=clip_id,
                    transcript=entry.get("transcript", "(stub)"),
                    lang=entry.get("lang", "en"),
                    translations=entry.get("translations", {}),
                    hazard=hazard,
                    silent=False,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not load SPIRIT_STUB_SCRIPT: %s", exc)

    return SpiritReading(
        clip_id=clip_id,
        transcript="(offline)",
        lang="en",
        translations={},
        hazard=None,
        silent=False,
    )


# ── Timing constants ─────────────────────────────────────────────────────────
# Both values are overridable via environment variables for tuning and tests.

def _hedge_after() -> float:
    """Seconds to wait for the first request before firing the hedge."""
    return float(os.environ.get("GEMINI_HEDGE_AFTER", "6"))


def _total_timeout() -> float:
    """Hard budget for the whole hedged operation before returning the silent reading."""
    return float(os.environ.get("GEMINI_TOTAL_TIMEOUT", "20"))


# ── Shared HTTP client for Vertex ────────────────────────────────────────────
# Building an AsyncClient is expensive (SSL context load, ~0.5 s on Windows),
# so one client is created lazily — in a worker thread, never on the event
# loop — and reused for every Spirit Box call.
#
# The client carries no timeout itself; per-request timeouts are set at call
# time so the hedging logic can pass the remaining budget to each attempt.

_shared_client: Optional[httpx.AsyncClient] = None
_client_lock: Optional[asyncio.Lock] = None


def _build_client() -> httpx.AsyncClient:
    # No default timeout — each _call_vertex invocation passes its own timeout.
    return httpx.AsyncClient(timeout=None)


async def _get_shared_client() -> httpx.AsyncClient:
    global _shared_client, _client_lock
    if _client_lock is None:
        _client_lock = asyncio.Lock()
    async with _client_lock:
        if _shared_client is None or _shared_client.is_closed:
            _shared_client = await asyncio.to_thread(_build_client)
        return _shared_client


# ── Vertex AI call ────────────────────────────────────────────────────────────

async def _call_vertex(
    audio_bytes: bytes,
    mime: str,
    target_langs: list[str],
    clip_id: str,
    timeout: float,
) -> SpiritReading:
    """
    Call Vertex AI generateContent and parse the JSON response.

    `timeout` is the per-request wall-clock budget in seconds.  Callers set it
    to the remaining hedging budget so a straggler can never outlive the total
    deadline.  Raises on HTTP error or timeout — callers catch and return a
    silent reading.
    """
    project = os.environ["GCP_PROJECT"]
    location = os.environ.get("GCP_LOCATION", "global")
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash-preview-04-17")

    endpoint = _endpoint_url(project, location, model)

    # _get_bearer_token() calls requests.Session.send() (the google-auth
    # transport) synchronously.  Running it on the loop would stall every
    # other coroutine for the duration of the HTTP round-trip, so we push it
    # to a worker thread.  base64-encoding large audio is also CPU-bound
    # enough to cause measurable jitter, so it goes in the same thread call.
    def _prepare() -> tuple[str, str]:
        token = _get_bearer_token()
        b64 = base64.b64encode(audio_bytes).decode()
        return token, b64

    token, audio_b64 = await asyncio.to_thread(_prepare)
    langs_note = (
        f"Translate into these languages: {', '.join(target_langs)}."
        if target_langs
        else "No translations needed."
    )
    # thinkingConfig reduces rumination tokens; overridable via GEMINI_THINKING.
    # LOW is compatible with gemini-2.5-flash; MINIMAL was rejected with HTTP 400.
    thinking_level = os.environ.get("GEMINI_THINKING", "LOW")

    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": mime,
                            "data": audio_b64,
                        }
                    },
                    {"text": langs_note},
                ],
            }
        ],
        "systemInstruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": _RESPONSE_SCHEMA,
            "temperature": 0,
            "thinkingConfig": {"thinkingBudget": -1}
            if thinking_level == "OFF"
            else {"thinkingLevel": thinking_level},
        },
    }

    # Constructing an httpx.AsyncClient synchronously loads an SSL context
    # (~0.4–0.5 s on Windows), which would stall the loop on every clip if we
    # created a fresh client per call.  A single shared client is created
    # lazily in a worker thread and reused for the lifetime of the process.
    client = await _get_shared_client()
    resp = await client.post(
        endpoint,
        headers={
            "Authorization": f"Bearer {token}",
            # User-delegated ADC credentials need this header so GCP can
            # attribute quota to the correct project.
            "x-goog-user-project": project,
        },
        json=payload,
        timeout=timeout,
    )
    resp.raise_for_status()

    data = resp.json()
    # Vertex wraps the model output in candidates[0].content.parts[0].text
    raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed: dict = json.loads(raw_text)

    # Build hazard from the flat fields (hazard_type, hazard_severity, etc.).
    # "none" means no hazard; anything else is a live road condition.
    hazard: Optional[Hazard] = None
    htype = str(parsed.get("hazard_type", "none"))
    if htype in VALID_HAZARD_TYPES:
        severity = max(1, min(3, int(parsed.get("hazard_severity", 1))))
        hazard = Hazard(
            type=htype,
            severity=severity,
            summary=str(parsed.get("hazard_summary", "")),
            cleared=bool(parsed.get("hazard_cleared", False)),
        )

    # translations come back as [{lang, text}, …]; convert to {lang: text} dict.
    raw_translations: list = parsed.get("translations", [])
    translations: dict[str, str] = {}
    for item in raw_translations:
        if isinstance(item, dict) and "lang" in item and "text" in item:
            if item["lang"] in target_langs:
                translations[item["lang"]] = item["text"]

    return SpiritReading(
        clip_id=clip_id,
        transcript=str(parsed.get("transcript", "")),
        lang=str(parsed.get("lang", "en")),
        translations=translations,
        hazard=hazard,
        silent=False,
    )


# ── Hedged request orchestration ─────────────────────────────────────────────

def _silent_reading(clip_id: str) -> SpiritReading:
    return SpiritReading(
        clip_id=clip_id,
        transcript="the spirits are silent",
        lang="en",
        translations={},
        hazard=None,
        silent=True,
    )


async def _attempt(
    audio_bytes: bytes,
    mime: str,
    target_langs: list[str],
    clip_id: str,
    timeout: float,
):
    """
    One Vertex attempt, never raising (except cancellation).

    Failures are returned as their exception object so asyncio.wait() can
    race a failed attempt against a still-running hedge without the exception
    escaping before the other side had its chance.
    """
    try:
        return await _call_vertex(audio_bytes, mime, target_langs, clip_id, timeout)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        return exc


async def _await_cancelled(tasks: list[asyncio.Task]) -> None:
    """Give cancelled tasks a tick so their cancellation is observed (and logged by fakes)."""
    for t in tasks:
        try:
            await t
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


async def _hedged_call(
    audio_bytes: bytes,
    mime: str,
    target_langs: list[str],
    clip_id: str,
    hedge_after: float,
    total: float,
) -> SpiritReading:
    """
    Race up to two identical Vertex requests (Requirement 4.3).

    The first request is sent immediately with the full budget.  If it has
    not produced a response within `hedge_after` seconds — or it failed
    outright — one identical second request is fired with the remaining
    budget.  The first response wins; the loser is cancelled.  If nothing
    succeeds within `total` seconds a TimeoutError is raised and the caller
    returns the silent reading.
    """
    loop = asyncio.get_running_loop()
    start = loop.time()
    deadline = start + total

    first = asyncio.create_task(_attempt(audio_bytes, mime, target_langs, clip_id, total))

    result = None
    try:
        # shield() so a hedge-window timeout leaves the first attempt running.
        result = await asyncio.wait_for(asyncio.shield(first), hedge_after)
    except asyncio.TimeoutError:
        result = None  # first is still in flight — hedge now

    # A result here is either a SpiritReading (fast winner, no hedge needed)
    # or an Exception returned by _attempt (fast failure — hedge immediately).
    if result is not None and not isinstance(result, Exception):
        return result

    remaining = max(deadline - loop.time(), 0.05)
    hedge = asyncio.create_task(
        _attempt(audio_bytes, mime, target_langs, clip_id, remaining)
    )

    tasks: list[asyncio.Task] = [first, hedge]
    while tasks:
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        done, still = await asyncio.wait(
            tasks, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
        )
        if not done:
            break  # budget exhausted
        for t in done:
            r = t.result()
            if not isinstance(r, Exception):
                for p in still:
                    p.cancel()
                await _await_cancelled([p for p in still])
                return r
        # The finished task(s) failed; keep waiting for the other one.
        tasks = list(still)

    # No winner within the budget — cancel everything and give up.
    for t in (first, hedge):
        if not t.done():
            t.cancel()
    await _await_cancelled([t for t in (first, hedge) if not t.done()])
    raise TimeoutError(
        f"Spirit Box exceeded total budget of {total:.1f}s"
    )


# ── Public API ────────────────────────────────────────────────────────────────

async def read(
    audio_bytes: bytes,
    mime: str,
    target_langs: list[str],
    clip_id: str = "",
) -> SpiritReading:
    """
    Analyse a voice clip.

    Uses the Vertex AI Gemini model when credentials are present; falls back to
    the offline stub otherwise.  The live path hedges its request (see
    _hedged_call).  AI failure (both attempts dead, total timeout, HTTP error)
    also yields a stub so delivery is never blocked.
    """
    if not _credentials_available():
        return _stub_reading(clip_id)

    hedge_after = _hedge_after()
    total = _total_timeout()
    # A hedge window at or beyond the total budget would never fire.
    if total <= hedge_after:
        total = hedge_after + 0.5

    try:
        return await _hedged_call(
            audio_bytes, mime, target_langs, clip_id, hedge_after, total
        )
    except Exception as exc:  # noqa: BLE001
        # Log class and message so this never fails quietly.
        logger.warning(
            "Spirit Box unavailable (%s: %s); falling back to silent reading.",
            type(exc).__name__,
            exc,
        )
        return _silent_reading(clip_id)
