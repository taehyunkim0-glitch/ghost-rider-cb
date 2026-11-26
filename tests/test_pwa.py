"""
Tests for the PWA shell: manifest, service worker, and icon files.
"""
import json
import pathlib

WEB = pathlib.Path(__file__).parent.parent / "web"
ICONS = WEB / "icons"


# ── manifest.webmanifest ──────────────────────────────────────────────────────

def test_manifest_exists():
    assert (WEB / "manifest.webmanifest").exists()


def test_manifest_valid_json():
    text = (WEB / "manifest.webmanifest").read_text(encoding="utf-8")
    data = json.loads(text)
    assert isinstance(data, dict)


def test_manifest_required_fields():
    data = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    for field in ("name", "short_name", "start_url", "display", "icons"):
        assert field in data, f"manifest missing '{field}'"


def test_manifest_icons_reference_existing_files():
    data = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    for entry in data["icons"]:
        # src is an absolute URL path like /icons/icon-192.png
        relative = entry["src"].lstrip("/")
        path = WEB / relative
        assert path.exists(), f"Icon referenced in manifest not found: {path}"


def test_manifest_has_maskable_icon():
    data = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    purposes = {entry.get("purpose", "") for entry in data["icons"]}
    assert "maskable" in purposes, "No maskable icon in manifest"


def test_manifest_theme_color_dark():
    data = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    # Theme should be the near-black palette colour
    assert data.get("theme_color") == "#0a0b0c"


# ── Icons ─────────────────────────────────────────────────────────────────────

def test_icon_192_exists():
    assert (ICONS / "icon-192.png").exists()


def test_icon_512_exists():
    assert (ICONS / "icon-512.png").exists()


def test_maskable_512_exists():
    assert (ICONS / "maskable-512.png").exists()


def test_icon_svg_exists():
    assert (ICONS / "icon.svg").exists()


def test_icon_pngs_are_valid_png_signature():
    """Check the 8-byte PNG magic number."""
    PNG_SIG = b"\x89PNG\r\n\x1a\n"
    for name in ("icon-192.png", "icon-512.png", "maskable-512.png"):
        data = (ICONS / name).read_bytes()
        assert data[:8] == PNG_SIG, f"{name} does not start with PNG signature"


def test_icon_pngs_are_non_trivial():
    """PNGs should be large enough to contain actual pixels."""
    for name in ("icon-192.png", "icon-512.png", "maskable-512.png"):
        size = (ICONS / name).stat().st_size
        assert size > 500, f"{name} is suspiciously small ({size} bytes)"


def test_svg_contains_ghost_shape():
    """SVG must contain a path element for the ghost body."""
    svg = (ICONS / "icon.svg").read_text(encoding="utf-8")
    assert "<path" in svg or "<circle" in svg, "SVG appears empty"
    assert "#a855f7" in svg or "a855f7" in svg.lower(), "Ghost purple colour missing from SVG"


# ── Service worker ────────────────────────────────────────────────────────────

def test_sw_exists():
    assert (WEB / "sw.js").exists()


def test_sw_references_shell_cache():
    text = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "SHELL_CACHE" in text or "ghost-shell" in text


def test_sw_never_caches_api():
    text = (WEB / "sw.js").read_text(encoding="utf-8")
    # Must have an explicit rule that skips /api/ paths
    assert "/api/" in text, "SW must explicitly exclude /api/ from caching"


def test_sw_never_caches_ws():
    text = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "/ws" in text or "websocket" in text.lower(), \
        "SW must explicitly exclude WebSocket requests"


def test_sw_never_caches_clips():
    text = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "/clips/" in text, "SW must explicitly exclude /clips/ from caching"


def test_sw_has_install_event():
    text = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "install" in text


def test_sw_has_activate_event():
    text = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "activate" in text


def test_sw_has_fetch_event():
    text = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "fetch" in text


def test_sw_network_first_for_html():
    text = (WEB / "sw.js").read_text(encoding="utf-8")
    # The networkFirstHtml function (or equivalent) must exist
    assert "networkFirst" in text or "network-first" in text.lower() or \
        ("document" in text and "network" in text.lower()), \
        "SW must use network-first strategy for HTML"


def test_index_html_has_manifest_link():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'rel="manifest"' in html


def test_index_html_registers_sw():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert "serviceWorker" in html and "register" in html


# ── Bug 2 regression: PTT must not cover map centre when open ─────────────────

def test_css_has_map_open_ptt_dock():
    """
    When the map drawer is open, .map-open #ptt-wrap must be docked to a fixed
    corner so the PTT button does not hide the rider marker at the map centre.
    Regression for Bug 2 (Requirement 6.4).
    """
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert "map-open" in css, "style.css must define .map-open dock rules"
    assert "position: fixed" in css or "position:fixed" in css, \
        "map-open dock must use position: fixed"
    # The docked PTT must still be at least 64px (enforced in the CSS rules)
    assert "64px" in css, "Docked PTT must specify a 64px dimension"


def test_app_js_toggles_map_open_class():
    """
    toggleMapDrawer in app.js must toggle the map-open class on #app when the
    map drawer opens/closes.  Regression for Bug 2 (Requirement 6.4).
    """
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert "map-open" in js, (
        "app.js must toggle the 'map-open' class on #app when the map drawer "
        "opens/closes so the CSS PTT dock rules take effect."
    )
