/**
 * map.js — Leaflet map and ghost pin overlay for Ghost Rider CB.
 *
 * Exports:
 *   initMap(onProximityWarning) → void
 *     Initialises the Leaflet map inside #map.
 *     onProximityWarning(ghost) is called once per ghost when the rider
 *     enters WARN_RADIUS_M of a severity ≥2 ghost.
 *
 *   upsertGhost(ghost) → void   add or update a ghost pin
 *   removeGhost(id)    → void   remove a ghost pin
 *   updatePosition(lat, lon) → void  update rider location, check proximity
 */

// Leaflet is loaded from CDN in index.html and available as window.L.

const WARN_RADIUS_M = 300;    // metres — must match server WARN_RADIUS_M
const HAZARD_EMOJI = {
  ice:            '🧊',
  flood:          '🌊',
  closed_entrance:'🚪',
  police_check:   '🚔',
  crash:          '💥',
  road_work:      '🚧',
  dangerous_dog:  '🐕',
  other:          '☠',
};

let _map         = null;
let _riderMarker = null;
let _onWarn      = null;

// ghost id → Leaflet marker
const _markers   = new Map();
// ghost id → ghost data (for proximity checks)
const _ghosts    = new Map();
// ghost ids for which a proximity warning has already been spoken
const _warned    = new Set();

// ── SVG ghost icon factory ────────────────────────────────────────────────────
/**
 * Returns a Leaflet DivIcon that renders an SVG ghost shape.
 * opacity ∈ [0, 1] controls transparency.
 * severity 1–3 controls the glow intensity.
 */
function ghostIcon(type, severity, opacity) {
  const emoji  = HAZARD_EMOJI[type] || '👻';
  const glow   = ['none', '0 0 6px #a855f7', '0 0 12px #a855f7', '0 0 20px #a855f7, 0 0 40px #a855f7'][severity] || 'none';
  const size   = 40 + (severity - 1) * 6;  // 40 / 46 / 52 px

  // The ghost SVG: a simple rounded body with two "leg bumps" and two dots eyes.
  const svg = `
<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 50 60" style="opacity:${opacity}">
  <defs>
    <filter id="gf" x="-40%" y="-40%" width="180%" height="180%">
      <feGaussianBlur stdDeviation="3" result="blur"/>
      <feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>
    </filter>
  </defs>
  <!-- body -->
  <path d="M5,55 L5,22 Q5,5 25,5 Q45,5 45,22 L45,55
           Q40,50 35,55 Q30,50 25,55 Q20,50 15,55 Q10,50 5,55 Z"
        fill="rgba(168,85,247,0.85)" filter="url(#gf)" />
  <!-- eyes -->
  <circle cx="18" cy="26" r="4" fill="white"/>
  <circle cx="32" cy="26" r="4" fill="white"/>
  <circle cx="19" cy="27" r="2" fill="#1a0a2e"/>
  <circle cx="33" cy="27" r="2" fill="#1a0a2e"/>
  <!-- emoji hazard badge -->
  <text x="25" y="48" text-anchor="middle" font-size="12" dy="0">${emoji}</text>
</svg>`.trim();

  return L.divIcon({
    html: `<div style="filter:drop-shadow(${glow})">${svg}</div>`,
    className: 'ghost-marker',
    iconSize:  [size, size],
    iconAnchor:[size/2, size],
    popupAnchor:[0, -size],
  });
}

// ── Rider position icon ───────────────────────────────────────────────────────
function riderIcon() {
  return L.divIcon({
    html: `<div style="
      width:16px;height:16px;border-radius:50%;
      background:#e8a020;
      box-shadow:0 0 10px #e8a020,0 0 20px rgba(232,160,32,0.4);
      border:2px solid #0a0b0c;
    "></div>`,
    className: 'rider-dot',
    iconSize:  [16,16],
    iconAnchor:[8,8],
  });
}

// ── Proximity check ───────────────────────────────────────────────────────────
function haversine(lat1, lon1, lat2, lon2) {
  const R = 6_371_000;
  const toRad = d => d * Math.PI / 180;
  const dLat  = toRad(lat2 - lat1);
  const dLon  = toRad(lon2 - lon1);
  const a = Math.sin(dLat/2)**2
          + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon/2)**2;
  return 2 * R * Math.asin(Math.sqrt(a));
}

function checkProximity(lat, lon) {
  _ghosts.forEach((ghost, id) => {
    if (_warned.has(id)) return;
    if (ghost.severity < 2) return;
    const dist = haversine(lat, lon, ghost.lat, ghost.lon);
    if (dist <= WARN_RADIUS_M) {
      _warned.add(id);
      _onWarn?.(ghost);
      speakWarning(ghost);
    }
  });
}

// ── Speech synthesis for proximity warning ────────────────────────────────────
function speakWarning(ghost) {
  if (!window.speechSynthesis) return;
  const type = ghost.type?.replace(/_/g, ' ') || 'hazard';
  const msg  = ghost.summary || `${type} ahead`;
  const utt  = new SpeechSynthesisUtterance(`Warning: ${msg}`);
  utt.rate   = 1.1;
  utt.pitch  = 0.9;
  window.speechSynthesis.speak(utt);
}

// ── Public API ────────────────────────────────────────────────────────────────

/**
 * Initialise the Leaflet map inside #map.
 * @param {(ghost: object) => void} onProximityWarning
 */
export function initMap(onProximityWarning) {
  _onWarn = onProximityWarning;

  if (!window.L) {
    console.warn('Leaflet not loaded yet; map disabled.');
    return;
  }

  _map = L.map('map', {
    center: [51.5, -0.1],   // London as a default; snaps to rider when geo arrives
    zoom:   13,
    zoomControl: true,
    attributionControl: true,
  });

  L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution:
      '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    maxZoom: 19,
    // Dark-ish tiles via OSM — no proprietary key needed
  }).addTo(_map);

  // Apply a CSS invert + hue-rotate to make the tile layer look night-mode
  // We do this via a pane CSS class added to the map container.
  _map.getContainer().classList.add('dark-tiles');
}

/**
 * Add or update a ghost marker.
 * @param {{ id, type, severity, summary, lat, lon, opacity }} ghost
 */
export function upsertGhost(ghost) {
  if (!_map) return;
  _ghosts.set(ghost.id, ghost);

  const icon = ghostIcon(ghost.type, ghost.severity, ghost.opacity ?? 1);

  if (_markers.has(ghost.id)) {
    const m = _markers.get(ghost.id);
    m.setLatLng([ghost.lat, ghost.lon]);
    m.setIcon(icon);
  } else {
    const m = L.marker([ghost.lat, ghost.lon], { icon })
      .addTo(_map)
      .bindPopup(_popupHtml(ghost), { className: 'ghost-popup' });
    _markers.set(ghost.id, m);
  }
}

/**
 * Remove a ghost marker by id.
 * @param {string} id
 */
export function removeGhost(id) {
  if (_markers.has(id)) {
    _markers.get(id).remove();
    _markers.delete(id);
  }
  _ghosts.delete(id);
  _warned.delete(id);
}

/**
 * Update the rider's position on the map and check ghost proximity.
 * @param {number} lat
 * @param {number} lon
 */
export function updatePosition(lat, lon) {
  if (!_map) return;

  if (_riderMarker) {
    _riderMarker.setLatLng([lat, lon]);
  } else {
    _riderMarker = L.marker([lat, lon], { icon: riderIcon(), zIndexOffset: 1000 })
      .addTo(_map)
      .bindPopup('You are here');
    // Pan the map to the rider on first fix
    _map.setView([lat, lon], 15);
  }

  checkProximity(lat, lon);
}

// ── Helpers ───────────────────────────────────────────────────────────────────
function _popupHtml(ghost) {
  const emoji   = HAZARD_EMOJI[ghost.type] || '👻';
  const severity= '⚡'.repeat(ghost.severity || 1);
  const confirms= ghost.confirmations > 1
    ? `<br><small>${ghost.confirmations} riders confirmed</small>` : '';
  return `
    <div class="ghost-popup-inner">
      <strong>${emoji} ${(ghost.type||'').replace(/_/g,' ')}</strong>
      ${severity}${confirms}
      <p>${ghost.summary || ''}</p>
    </div>
  `;
}
