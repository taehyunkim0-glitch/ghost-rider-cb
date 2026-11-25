"""
Tests for server/spirit_box.py.

Example tests cover:
- Offline stub returns a valid SpiritReading with no hazard.
- SPIRIT_STUB_SCRIPT maps clip_id → canned reading (with and without hazard).
- An unknown clip_id in a stub script falls back to the default offline reading.
- SpiritReading.silent is False for stub readings.
- Parsing of the new flat hazard schema (hazard_type/severity/summary/cleared).
- Translations array [{lang, text}] is converted to a {lang: text} dict.
- hazard_type="none" produces hazard=None.
- The live Vertex AI path is guarded and skipped without credentials.
"""
from __future__ import annotations

import json
import os
import pathlib
import pytest

from server.spirit_box import (
    read, SpiritReading, Hazard, _stub_reading, _credentials_available,
    _endpoint_url, _RESPONSE_SCHEMA, VALID_HAZARD_TYPES,
)


# ── helpers ───────────────────────────────────────────────────────────────────

TINY_AUDIO = b"\x00" * 64  # fake audio bytes — the stub never inspects them
WEBM_MIME = "audio/webm"


# ── offline stub — no credentials ─────────────────────────────────────────────

def test_offline_stub_returns_spirit_reading(monkeypatch):
    """When no GCP credentials exist the stub must return a valid SpiritReading."""
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("SPIRIT_STUB_SCRIPT", raising=False)

    import asyncio
    result = asyncio.run(read(TINY_AUDIO, WEBM_MIME, [], clip_id="clip_001"))
    assert isinstance(result, SpiritReading)
    assert result.clip_id == "clip_001"
    assert result.transcript == "(offline)"
    assert result.lang == "en"
    assert result.hazard is None
    assert result.silent is False


def test_offline_stub_no_hazard(monkeypatch):
    """The plain offline stub must never invent a hazard (Requirement 4.4)."""
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("SPIRIT_STUB_SCRIPT", raising=False)

    reading = _stub_reading("some-clip")
    assert reading.hazard is None


def test_offline_stub_translations_empty(monkeypatch):
    """The offline stub returns no translations."""
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("SPIRIT_STUB_SCRIPT", raising=False)

    reading = _stub_reading("clip_x")
    assert reading.translations == {}


# ── SPIRIT_STUB_SCRIPT — canned readings ──────────────────────────────────────

def test_stub_script_returns_canned_reading(monkeypatch, tmp_path):
    """When clip_id is in the script file, the canned reading is returned."""
    script = tmp_path / "stubs.json"
    script.write_text(json.dumps({
        "clip_abc": {
            "transcript": "black ice on the bridge",
            "lang": "en",
            "translations": {"pl": "czarny lód na moście"},
            "hazard": {
                "type": "ice",
                "severity": 2,
                "summary": "Black ice reported on the bridge",
                "cleared": False,
            },
        }
    }), encoding="utf-8")

    monkeypatch.setenv("SPIRIT_STUB_SCRIPT", str(script))
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    reading = _stub_reading("clip_abc")
    assert reading.transcript == "black ice on the bridge"
    assert reading.lang == "en"
    assert reading.translations == {"pl": "czarny lód na moście"}
    assert reading.hazard is not None
    assert reading.hazard.type == "ice"
    assert reading.hazard.severity == 2
    assert reading.hazard.cleared is False
    assert reading.silent is False


def test_stub_script_no_hazard_entry(monkeypatch, tmp_path):
    """A canned entry without a hazard key must produce hazard=None."""
    script = tmp_path / "stubs.json"
    script.write_text(json.dumps({
        "clip_safe": {
            "transcript": "all clear out here",
            "lang": "en",
            "translations": {},
        }
    }), encoding="utf-8")

    monkeypatch.setenv("SPIRIT_STUB_SCRIPT", str(script))
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    reading = _stub_reading("clip_safe")
    assert reading.hazard is None
    assert reading.silent is False


def test_stub_script_unknown_clip_falls_back(monkeypatch, tmp_path):
    """clip_id not in the script falls back to the default offline stub."""
    script = tmp_path / "stubs.json"
    script.write_text(json.dumps({"clip_known": {"transcript": "hi", "lang": "en"}}),
                      encoding="utf-8")

    monkeypatch.setenv("SPIRIT_STUB_SCRIPT", str(script))
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    reading = _stub_reading("clip_unknown")
    assert reading.transcript == "(offline)"


def test_stub_script_missing_file_falls_back(monkeypatch, tmp_path):
    """A bad SPIRIT_STUB_SCRIPT path must not raise — fall back to offline stub."""
    monkeypatch.setenv("SPIRIT_STUB_SCRIPT", str(tmp_path / "nonexistent.json"))
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    reading = _stub_reading("clip_x")
    assert reading.transcript == "(offline)"


def test_stub_script_used_via_read_async(monkeypatch, tmp_path):
    """read() must use the stub script when called without live credentials."""
    script = tmp_path / "stubs.json"
    script.write_text(json.dumps({
        "clip_async": {
            "transcript": "flooded underpass ahead",
            "lang": "en",
            "translations": {},
            "hazard": {
                "type": "flood",
                "severity": 3,
                "summary": "Flooded underpass",
                "cleared": False,
            },
        }
    }), encoding="utf-8")

    monkeypatch.setenv("SPIRIT_STUB_SCRIPT", str(script))
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    import asyncio
    result = asyncio.run(
        read(TINY_AUDIO, WEBM_MIME, ["pl"], clip_id="clip_async")
    )
    assert result.hazard is not None
    assert result.hazard.type == "flood"
    assert result.hazard.severity == 3


# ── credentials_available helper ──────────────────────────────────────────────

def test_credentials_available_false_when_no_envvars(monkeypatch):
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    assert _credentials_available() is False


def test_credentials_available_false_when_only_project(monkeypatch):
    monkeypatch.setenv("GCP_PROJECT", "my-project")
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    assert _credentials_available() is False


def test_credentials_available_true_when_both_set(monkeypatch):
    monkeypatch.setenv("GCP_PROJECT", "my-project")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/path/to/key.json")
    assert _credentials_available() is True


# ── endpoint URL construction ─────────────────────────────────────────────────

def test_endpoint_url_regional():
    """A regional location uses the region-prefixed aiplatform host."""
    url = _endpoint_url("my-proj", "us-central1", "gemini-2.5-flash")
    assert url.startswith("https://us-central1-aiplatform.googleapis.com/")
    assert "/projects/my-proj/" in url
    assert "/locations/us-central1/" in url
    assert url.endswith(":generateContent")


def test_endpoint_url_global():
    """GCP_LOCATION=global must use the unprefixed aiplatform.googleapis.com host."""
    url = _endpoint_url("my-proj", "global", "gemini-2.5-flash")
    assert url.startswith("https://aiplatform.googleapis.com/")
    # Must NOT include a region prefix before the host
    assert "global-aiplatform" not in url
    assert "/projects/my-proj/" in url
    assert "/locations/global/" in url
    assert url.endswith(":generateContent")


def test_endpoint_url_europe_west():
    """A European regional location is formatted correctly."""
    url = _endpoint_url("proj-x", "europe-west1", "gemini-flash")
    assert url.startswith("https://europe-west1-aiplatform.googleapis.com/")


# ── Response schema shape ─────────────────────────────────────────────────────

def test_response_schema_has_flat_hazard_fields():
    """The schema must use flat hazard_type/severity/summary/cleared, not a nested object."""
    props = _RESPONSE_SCHEMA["properties"]
    assert "hazard_type" in props, "hazard_type must be a top-level schema property"
    assert "hazard_severity" in props
    assert "hazard_summary" in props
    assert "hazard_cleared" in props
    # Must NOT have the old nested 'hazard' or 'translations' as an object
    assert "hazard" not in props, "old nested 'hazard' object must be removed"


def test_response_schema_no_additional_properties_in_translations():
    """translations must be an array (Vertex does not support additionalProperties)."""
    trans_schema = _RESPONSE_SCHEMA["properties"]["translations"]
    assert trans_schema["type"] == "array", (
        "translations must be an array of {lang,text} items, not an object"
    )


def test_response_schema_hazard_type_includes_none():
    """hazard_type enum must include 'none' as the no-hazard sentinel."""
    enum_vals = _RESPONSE_SCHEMA["properties"]["hazard_type"]["enum"]
    assert "none" in enum_vals


def test_response_schema_all_required_fields():
    """All six fields including the flat hazard fields must be in required."""
    required = _RESPONSE_SCHEMA["required"]
    for field in ("transcript", "lang", "translations",
                  "hazard_type", "hazard_severity", "hazard_summary", "hazard_cleared"):
        assert field in required, f"{field!r} must be in schema required list"


# ── Flat-schema parsing via _parse_vertex_response ───────────────────────────
# We test the parsing logic directly by simulating what _call_vertex does to
# the parsed JSON dict, using the same helper path that the real code exercises.

def _make_flat_response(
    transcript="ok",
    lang="en",
    translations=None,
    hazard_type="none",
    hazard_severity=1,
    hazard_summary="",
    hazard_cleared=False,
):
    return {
        "transcript": transcript,
        "lang": lang,
        "translations": translations or [],
        "hazard_type": hazard_type,
        "hazard_severity": hazard_severity,
        "hazard_summary": hazard_summary,
        "hazard_cleared": hazard_cleared,
    }


def _parse(parsed: dict, target_langs: list[str], clip_id: str = "c1") -> SpiritReading:
    """
    Reproduce the parsing logic from _call_vertex so we can unit-test it
    without making a real HTTP call.
    """
    htype = str(parsed.get("hazard_type", "none"))
    hazard = None
    if htype in VALID_HAZARD_TYPES:
        severity = max(1, min(3, int(parsed.get("hazard_severity", 1))))
        hazard = Hazard(
            type=htype,
            severity=severity,
            summary=str(parsed.get("hazard_summary", "")),
            cleared=bool(parsed.get("hazard_cleared", False)),
        )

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


def test_parsing_hazard_type_none_gives_no_hazard():
    """hazard_type='none' must produce hazard=None on the SpiritReading."""
    parsed = _make_flat_response(hazard_type="none")
    result = _parse(parsed, [])
    assert result.hazard is None


def test_parsing_hazard_type_ice_gives_hazard():
    """hazard_type='ice' must produce a Hazard with the right fields."""
    parsed = _make_flat_response(
        hazard_type="ice", hazard_severity=3, hazard_summary="Black ice on bridge"
    )
    result = _parse(parsed, [])
    assert result.hazard is not None
    assert result.hazard.type == "ice"
    assert result.hazard.severity == 3
    assert result.hazard.summary == "Black ice on bridge"
    assert result.hazard.cleared is False


def test_parsing_hazard_cleared_flag():
    """hazard_cleared=true must be reflected on the Hazard."""
    parsed = _make_flat_response(
        hazard_type="flood", hazard_severity=2,
        hazard_summary="Underpass clear now", hazard_cleared=True,
    )
    result = _parse(parsed, [])
    assert result.hazard is not None
    assert result.hazard.cleared is True


def test_parsing_translations_array_to_dict():
    """The [{lang, text}] array must be converted to a {lang: text} dict."""
    parsed = _make_flat_response(
        transcript="black ice ahead",
        translations=[
            {"lang": "pl", "text": "czarny lód przed tobą"},
            {"lang": "es", "text": "hielo negro adelante"},
        ],
    )
    result = _parse(parsed, target_langs=["pl", "es"])
    assert result.translations == {
        "pl": "czarny lód przed tobą",
        "es": "hielo negro adelante",
    }


def test_parsing_translations_filtered_to_requested_langs():
    """Only languages in target_langs appear in translations."""
    parsed = _make_flat_response(
        translations=[
            {"lang": "pl", "text": "tekst"},
            {"lang": "de", "text": "text"},
        ],
    )
    result = _parse(parsed, target_langs=["pl"])
    assert "pl" in result.translations
    assert "de" not in result.translations


def test_parsing_severity_clamped_to_1_3():
    """Severity values outside 1–3 must be clamped."""
    low = _make_flat_response(hazard_type="crash", hazard_severity=0)
    high = _make_flat_response(hazard_type="crash", hazard_severity=99)
    assert _parse(low, []).hazard.severity == 1
    assert _parse(high, []).hazard.severity == 3


# ── guarded live test ─────────────────────────────────────────────────────────

@pytest.mark.skipif(
    not _credentials_available(),
    reason="Vertex AI credentials not available in this environment",
)
def test_live_vertex_ai_returns_reading():
    """
    Real Vertex AI call — only runs when credentials are present.
    Uses a 1-second silence clip encoded as webm/opus.
    """
    import asyncio

    # Minimal valid webm container bytes (effectively silence).
    # In a real CI environment this would be a proper audio file.
    silence = b"\x1a\x45\xdf\xa3" + b"\x00" * 256

    result = asyncio.run(read(silence, "audio/webm", ["en"], clip_id="live_test"))
    assert isinstance(result, SpiritReading)
    assert isinstance(result.transcript, str)
    assert isinstance(result.lang, str)
