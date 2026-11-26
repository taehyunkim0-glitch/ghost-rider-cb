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


# ── Bug 2 regression (revised): stacking-context fix ────────────────────────
# The original fix docked #ptt-wrap to position:fixed z-index 25 but left
# #radio-face with flex:1 and z-index:var(--z-ui) (30).  When the PTT was
# removed from the flex flow, #radio-face expanded to fill the full viewport
# and its z-index 30 painted over the map (z-index 20) AND over the docked
# PTT (z-index 25), making both invisible.
#
# Correct fix: when .map-open is set, #radio-face must have z-index < 20
# (the drawer z-index) and must NOT use flex:1 so it cannot grow to full
# viewport height.  #ptt-wrap stays at z-index 25 (above the drawer).

def test_map_open_radio_face_has_low_z_index():
    """
    .map-open #radio-face must declare a z-index lower than the drawer (20)
    so the open map drawer and the docked PTT are not covered by the radio
    face expanding behind them.
    """
    css = (WEB / "style.css").read_text(encoding="utf-8")

    # Find the .map-open #radio-face rule block
    # Strategy: locate "map-open #radio-face" then scan forward to the closing "}"
    idx = css.find("map-open #radio-face")
    assert idx != -1, "style.css must have a .map-open #radio-face rule"

    # Extract the rule body (up to the next top-level closing brace)
    block_start = css.index("{", idx)
    block_end = css.index("}", block_start)
    rule_body = css[block_start:block_end]

    # Must declare z-index
    assert "z-index" in rule_body, (
        ".map-open #radio-face must declare z-index so it does not cover the "
        "map drawer or the docked PTT"
    )

    # z-index value must be < 20 (the drawer z-index)
    import re
    m = re.search(r"z-index\s*:\s*(\d+)", rule_body)
    assert m is not None, (
        ".map-open #radio-face z-index must be a plain integer (not a var()) "
        "so we can verify it is below the drawer"
    )
    zi = int(m.group(1))
    assert zi < 20, (
        f".map-open #radio-face z-index is {zi}; must be < 20 (the drawer "
        "z-index) so the open map and docked PTT are visible above it"
    )


def test_map_open_radio_face_does_not_use_flex_1():
    """
    .map-open #radio-face must not use flex:1 / flex-grow:1, because that
    lets the section expand to fill the full viewport once #ptt-wrap leaves
    the flex flow, covering the open map drawer.
    """
    css = (WEB / "style.css").read_text(encoding="utf-8")

    idx = css.find("map-open #radio-face")
    assert idx != -1, "style.css must have a .map-open #radio-face rule"

    block_start = css.index("{", idx)
    block_end = css.index("}", block_start)
    rule_body = css[block_start:block_end]

    import re
    # flex: none  /  flex: 0  /  flex-shrink: ...  all prevent growing
    # flex: 1 (or flex-grow: 1) must NOT appear
    has_flex_grow = bool(re.search(r"\bflex\s*:\s*1\b", rule_body)) or \
                    bool(re.search(r"\bflex-grow\s*:\s*1\b", rule_body))
    assert not has_flex_grow, (
        ".map-open #radio-face must not use flex:1 or flex-grow:1 — this "
        "allows the section to cover the whole viewport and hide the map"
    )

    # Confirm it actively sets flex to something that prevents growth
    has_flex_none = bool(re.search(r"\bflex\s*:\s*none\b", rule_body)) or \
                    bool(re.search(r"\bflex-shrink\b", rule_body))
    assert has_flex_none, (
        ".map-open #radio-face should set flex:none or flex-shrink to prevent "
        "it from expanding when #ptt-wrap leaves the flex flow"
    )


def test_map_open_ptt_wrap_z_index_above_drawer():
    """
    .map-open #ptt-wrap must have a z-index strictly greater than 20 (the
    drawer z-index) AND strictly greater than the .map-open #radio-face
    z-index so the docked PTT is tappable above the map.
    """
    css = (WEB / "style.css").read_text(encoding="utf-8")
    import re

    # --- radio-face z-index ---
    idx_rf = css.find("map-open #radio-face")
    assert idx_rf != -1
    block_start = css.index("{", idx_rf)
    block_end = css.index("}", block_start)
    rf_body = css[block_start:block_end]
    m_rf = re.search(r"z-index\s*:\s*(\d+)", rf_body)
    assert m_rf, ".map-open #radio-face must declare a numeric z-index"
    zi_rf = int(m_rf.group(1))

    # --- ptt-wrap z-index (may be calc expression) ---
    idx_ptt = css.find("map-open #ptt-wrap")
    assert idx_ptt != -1, "style.css must have a .map-open #ptt-wrap rule"
    block_start2 = css.index("{", idx_ptt)
    block_end2 = css.index("}", block_start2)
    ptt_body = css[block_start2:block_end2]

    assert "z-index" in ptt_body, ".map-open #ptt-wrap must declare z-index"

    # Accept either a plain integer >= 21 or a calc(var(...) + N) where N > 0
    plain = re.search(r"z-index\s*:\s*(\d+)", ptt_body)
    calc_ = re.search(r"z-index\s*:\s*calc\(.*?\+\s*(\d+)\)", ptt_body)
    if plain:
        zi_ptt = int(plain.group(1))
        assert zi_ptt > 20, (
            f".map-open #ptt-wrap z-index {zi_ptt} must be > 20 (drawer z-index)"
        )
        assert zi_ptt > zi_rf, (
            f".map-open #ptt-wrap z-index {zi_ptt} must be > #radio-face z-index {zi_rf}"
        )
    elif calc_:
        offset = int(calc_.group(1))
        assert offset > 0, (
            "calc() offset must be positive to place PTT above the drawer"
        )
    else:
        raise AssertionError(
            f".map-open #ptt-wrap z-index value not recognised: {ptt_body!r}"
        )


def test_map_open_ptt_uses_position_fixed():
    """
    The docked PTT must use position:fixed so it stays anchored to the
    viewport corner regardless of scroll or layout changes.
    """
    css = (WEB / "style.css").read_text(encoding="utf-8")

    idx = css.find("map-open #ptt-wrap")
    assert idx != -1
    block_start = css.index("{", idx)
    block_end = css.index("}", block_start)
    ptt_body = css[block_start:block_end]

    assert "position" in ptt_body and "fixed" in ptt_body, (
        ".map-open #ptt-wrap must declare 'position: fixed' to anchor the "
        "docked PTT to the viewport corner above the open map drawer"
    )
