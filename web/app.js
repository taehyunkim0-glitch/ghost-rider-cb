/**
 * app.js — Ghost Rider CB client logic
 *
 * State machine:  idle → recording → sending → idle
 *
 * Responsibilities:
 *   - Onboarding: persist handle + language in localStorage
 *   - WebSocket connect with exponential backoff (1→2→4…15 s)
 *   - MediaRecorder PTT (hold-to-talk and tap-to-toggle modes)
 *   - 20-second recording cap
 *   - Upload via POST /api/clips with location
 *   - Roger beep after upload
 *   - Incoming clip queue: squelch → audio → next; never play own clip
 *   - Spirit Box reading → update transcript display
 *   - Ghost events forwarded to map.js
 *   - Media Session API for headset button
 *   - Listener count and presence updates
 */

import { initAudio, playSquelch, playRogerBeep, playStatic } from './radio.js';
import { initMap, upsertGhost, removeGhost, updatePosition } from './map.js';

// ── Constants ────────────────────────────────────────────────────────────────
const MAX_DURATION_MS = 20_000;
const CHANNELS = [
  '1 — Dead Zone',    '2 — Midnight Run',  '3 — The Howl',
  '4 — Bone Yard',    '5 — Grave Shift',   '6 — Dark Road',
  '7 — Witching Hour','8 — Shadow Route',  '9 — Emergency',
  '10 — Lost Souls',  '11 — The Crypt',    '12 — Night Watch',
  '13 — Graveyard Shift',
];
const DEFAULT_CHANNEL = '13';
const BACKOFF_STEPS   = [1000, 2000, 4000, 8000, 15000];
const LANGUAGES = [
  ['en', 'English'],
  ['ko', '한국어'],
  ['vi', 'Tiếng Việt'],
  ['es', 'Español'],
  ['pt', 'Português'],
  ['hi', 'हिन्दी'],
  ['zh', '中文'],
  ['ar', 'العربية'],
  ['ru', 'Русский'],
  ['pl', 'Polski'],
  ['ro', 'Română'],
  ['tr', 'Türkçe'],
  ['uk', 'Українська'],
  ['fr', 'Français'],
  ['de', 'Deutsch'],
  ['it', 'Italiano'],
];

// ── DOM refs ─────────────────────────────────────────────────────────────────
const $  = id => document.getElementById(id);
const onboardingEl  = $('onboarding');
const obHandleEl    = $('ob-handle');
const obLangEl      = $('ob-lang');
const obGoEl        = $('ob-go');
const chNumberEl    = $('ch-number');
const listenerEl    = $('listener-count');
const transcriptEl  = $('transcript-text');
const pttEl         = $('ptt');
const pttStatusEl   = $('ptt-status');
const modeToggleEl  = $('mode-toggle-pill');
const rxDotEl       = document.querySelector('.lamp-dot.rx');
const txDotEl       = document.querySelector('.lamp-dot.tx');
const signalBarsEl  = document.querySelectorAll('.sig-bar');
const toastEl       = $('toast');
const signalLostEl  = $('signal-lost');
const mapDrawerEl   = $('map-drawer');
const mapHandleEl   = $('map-handle-bar');
const ghostBadgeEl  = $('ghost-badge');
const chUpEl        = $('ch-up');
const chDownEl      = $('ch-down');

// ── App state ────────────────────────────────────────────────────────────────
let handle        = '';
let lang          = 'en';
let channel       = DEFAULT_CHANNEL;
let riderId       = null;      // assigned by server on WS connect
let tapMode       = false;     // false = hold-to-talk, true = tap-to-toggle
let recState      = 'idle';    // 'idle' | 'recording' | 'sending'
let mediaRecorder = null;
let recChunks     = [];
let recTimer      = null;      // setTimeout for 20 s cap
let recMime       = 'audio/webm';
let audioCtx      = null;
let audioUnlocked = false;
let ws            = null;
let wsConnected   = false;
let backoffIdx    = 0;
let reconnectTimer= null;
let position      = null;      // { lat, lon } or null
let ghostCount    = 0;

// Playback queue: array of { url, mime } objects
const playQueue   = [];
let   queueBusy   = false;

// ── Populate language picker ──────────────────────────────────────────────────
function populateLangPicker() {
  // Detect browser language: use the primary subtag (e.g. "ko" from "ko-KR")
  const browserLang = (navigator.language || 'en').split('-')[0].toLowerCase();
  const knownCodes  = new Set(LANGUAGES.map(([code]) => code));
  const defaultLang = knownCodes.has(browserLang) ? browserLang : 'en';

  LANGUAGES.forEach(([code, name]) => {
    const opt = document.createElement('option');
    opt.value = code;
    opt.textContent = name;
    if (code === defaultLang) opt.selected = true;
    obLangEl.appendChild(opt);
  });

  // Pre-select the detected language if the user hasn't saved one yet
  if (!localStorage.getItem('gr_lang')) {
    obLangEl.value = defaultLang;
  }
}

// ── Onboarding ───────────────────────────────────────────────────────────────
function checkOnboarding() {
  handle = localStorage.getItem('gr_handle') || '';
  lang   = localStorage.getItem('gr_lang')   || obLangEl.value || 'en';
  channel= localStorage.getItem('gr_channel')|| DEFAULT_CHANNEL;

  if (handle.length >= 2) {
    onboardingEl.classList.add('hidden');
    boot();
  }
  // Pre-fill if returning
  obHandleEl.value = handle;
  if (localStorage.getItem('gr_lang')) obLangEl.value = lang;
}

obGoEl.addEventListener('click', () => {
  const h = obHandleEl.value.trim();
  if (h.length < 2 || h.length > 16) {
    obHandleEl.style.borderColor = '#ef4444';
    return;
  }
  handle = h;
  lang   = obLangEl.value || 'en';
  localStorage.setItem('gr_handle',  handle);
  localStorage.setItem('gr_lang',    lang);
  localStorage.setItem('gr_channel', channel);
  onboardingEl.classList.add('hidden');
  boot();
});

obHandleEl.addEventListener('input', () => {
  obHandleEl.style.borderColor = '';
});

// ── Boot ──────────────────────────────────────────────────────────────────────
function boot() {
  updateChannelDisplay();
  initMap(onGhostWarning);
  connectWS();
  startGeolocation();
  setupPTT();
  setupMapDrawer();
  setupChannelControls();
  setupMediaSession();
}

// ── Channel display ───────────────────────────────────────────────────────────
function updateChannelDisplay() {
  // Pad channel number to 2 digits for a 7-segment look
  chNumberEl.textContent = channel.padStart(2, '0');
}

function setChannel(newCh) {
  channel = newCh;
  localStorage.setItem('gr_channel', channel);
  updateChannelDisplay();
  // Reconnect on new channel
  if (ws) { ws.close(); ws = null; }
  connectWS();
}

function setupChannelControls() {
  const nums = CHANNELS.map(c => c.split(' ')[0]);
  chUpEl?.addEventListener('click', () => {
    const idx = nums.indexOf(channel);
    const next = nums[(idx + 1) % nums.length];
    setChannel(next);
  });
  chDownEl?.addEventListener('click', () => {
    const idx = nums.indexOf(channel);
    const prev = nums[(idx - 1 + nums.length) % nums.length];
    setChannel(prev);
  });
}

// ── Geolocation ───────────────────────────────────────────────────────────────
function startGeolocation() {
  if (!navigator.geolocation) return;
  navigator.geolocation.watchPosition(
    pos => {
      position = {
        lat: Math.round(pos.coords.latitude  * 1e4) / 1e4,
        lon: Math.round(pos.coords.longitude * 1e4) / 1e4,
      };
      updatePosition(position.lat, position.lon);
    },
    err => console.warn('Geo error:', err.message),
    { enableHighAccuracy: true, maximumAge: 5000, timeout: 10000 }
  );
}

// ── WebSocket ─────────────────────────────────────────────────────────────────
function connectWS() {
  if (ws && ws.readyState <= 1) return;   // already open/connecting

  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url   = `${proto}://${location.host}/ws?channel=${encodeURIComponent(channel)}&handle=${encodeURIComponent(handle)}&lang=${encodeURIComponent(lang)}`;
  ws = new WebSocket(url);

  ws.addEventListener('open', () => {
    wsConnected = true;
    backoffIdx  = 0;
    setSignalLost(false);
    setSignalBars(4);
  });

  ws.addEventListener('message', e => {
    try { handleWsEvent(JSON.parse(e.data)); }
    catch { /* malformed frame — ignore */ }
  });

  ws.addEventListener('close', () => {
    wsConnected = false;
    riderId     = null;
    setSignalBars(0);
    setSignalLost(true);
    scheduleReconnect();
  });

  ws.addEventListener('error', () => {
    ws.close();
  });
}

function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  const delay = BACKOFF_STEPS[Math.min(backoffIdx, BACKOFF_STEPS.length - 1)];
  backoffIdx++;
  reconnectTimer = setTimeout(() => connectWS(), delay);
}

function handleWsEvent(msg) {
  switch (msg.event) {
    case 'hello':
      riderId = msg.rider_id;
      listenerEl.textContent = msg.listeners;
      break;
    case 'presence':
      listenerEl.textContent = msg.listeners;
      break;
    case 'clip':
      // Never play our own clip back
      if (msg.clip && msg.clip.rider_id !== riderId) {
        enqueue(msg.url, msg.clip.mime);
        flashRX();
      }
      break;
    case 'reading':
      showReading(msg);
      break;
    case 'ghost':
      if (msg.ghost) {
        upsertGhost(msg.ghost);
        updateGhostBadge(1);
      }
      break;
    case 'ghost_gone':
      if (msg.id) {
        removeGhost(msg.id);
        updateGhostBadge(-1);
      }
      break;
    case 'ghosts':
      if (Array.isArray(msg.list)) {
        ghostCount = 0;
        msg.list.forEach(g => { upsertGhost(g); ghostCount++; });
        refreshGhostBadge();
      }
      break;
  }
}

// ── Signal / presence UI ──────────────────────────────────────────────────────
function setSignalBars(n) {
  signalBarsEl.forEach((bar, i) => bar.classList.toggle('active', i < n));
}

function setSignalLost(lost) {
  signalLostEl.classList.toggle('visible', lost);
}

function flashRX() {
  rxDotEl?.classList.add('active');
  setTimeout(() => rxDotEl?.classList.remove('active'), 500);
}

function flashTX(on) {
  txDotEl?.classList.toggle('active', on);
}

// ── Ghost badge ───────────────────────────────────────────────────────────────
function updateGhostBadge(delta) {
  ghostCount = Math.max(0, ghostCount + delta);
  refreshGhostBadge();
}
function refreshGhostBadge() {
  ghostBadgeEl.textContent = ghostCount;
  ghostBadgeEl.classList.toggle('visible', ghostCount > 0);
}

// ── Transcript display ────────────────────────────────────────────────────────
function showReading(msg) {
  let text = msg.transcript || '';
  // Prefer a translation in the rider's preferred language
  if (msg.translations && msg.translations[lang]) {
    text = msg.translations[lang];
  }
  if (msg.silent) text = '👻 the spirits are silent';
  transcriptEl.textContent = text;
  // Brief glow flash
  transcriptEl.style.textShadow = '0 0 16px var(--amber)';
  setTimeout(() => { transcriptEl.style.textShadow = ''; }, 800);
}

// ── Playback queue ────────────────────────────────────────────────────────────
function enqueue(url, mime) {
  playQueue.push({ url, mime });
  if (!queueBusy) drainQueue();
}

async function drainQueue() {
  if (playQueue.length === 0) { queueBusy = false; return; }
  queueBusy = true;
  const item = playQueue.shift();

  // Unlock audio on first user interaction — browsers block autoplay
  if (!audioUnlocked) { queueBusy = false; playQueue.unshift(item); return; }

  try {
    const ctx    = initAudio();
    await playSquelch(ctx);
    const static_ = playStatic(ctx);
    await playClipAudio(item.url, item.mime);
    static_.stop();
  } catch (err) {
    console.warn('Playback error:', err);
  }

  // Small gap between clips
  setTimeout(() => drainQueue(), 200);
}

function playClipAudio(url, mime) {
  return new Promise((resolve, reject) => {
    const audio = new Audio(url);
    audio.setAttribute('playsinline', '');
    audio.addEventListener('ended', resolve);
    audio.addEventListener('error', reject);
    // Try to play; browsers may require user interaction
    audio.play().catch(reject);
  });
}

// ── PTT button setup ──────────────────────────────────────────────────────────
function setupPTT() {
  // Unlock audio and queue on first ANY touch/click on the page
  document.addEventListener('click',      unlockAudio, { once: true });
  document.addEventListener('touchstart', unlockAudio, { once: true });

  // Hold-to-talk (pointer events work for both touch and mouse)
  pttEl.addEventListener('pointerdown', onPttDown);
  pttEl.addEventListener('pointerup',   onPttUp);
  pttEl.addEventListener('pointerleave',onPttUp);
  pttEl.addEventListener('contextmenu', e => e.preventDefault());

  // Mode toggle pill
  modeToggleEl?.addEventListener('click', () => {
    tapMode = !tapMode;
    modeToggleEl.classList.toggle('on', tapMode);
    pttStatusEl.textContent = tapMode ? 'TAP TO TOGGLE' : 'HOLD TO TALK';
  });

  pttStatusEl.textContent = 'HOLD TO TALK';
}

function unlockAudio() {
  audioCtx      = initAudio();
  audioUnlocked = true;
  // Drain any clips that arrived before audio was unlocked
  if (!queueBusy && playQueue.length) drainQueue();
}

function onPttDown(e) {
  e.preventDefault();
  if (!audioUnlocked) unlockAudio();
  if (tapMode) {
    // Tap-to-toggle: single tap toggles
    if (recState === 'idle')      startRecording();
    else if (recState === 'recording') stopRecording();
    return;
  }
  // Hold mode: start on down, stop on up
  if (recState === 'idle') startRecording();
}

function onPttUp(e) {
  e.preventDefault();
  if (!tapMode && recState === 'recording') stopRecording();
}

// ── Recording ─────────────────────────────────────────────────────────────────
async function startRecording() {
  if (recState !== 'idle') return;
  recState = 'recording';
  recChunks = [];

  pttEl.classList.add('recording');
  flashTX(true);
  pttStatusEl.textContent = 'TRANSMITTING…';

  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    // Pick the best supported mime type
    recMime = chooseMime();
    mediaRecorder = new MediaRecorder(stream, { mimeType: recMime });
    mediaRecorder.addEventListener('dataavailable', e => {
      if (e.data.size > 0) recChunks.push(e.data);
    });
    mediaRecorder.addEventListener('stop', onRecorderStop);
    mediaRecorder.start(100);   // collect chunks every 100 ms

    // 20-second hard cap
    recTimer = setTimeout(() => stopRecording(), MAX_DURATION_MS);
  } catch (err) {
    console.error('Mic error:', err);
    recState = 'idle';
    pttEl.classList.remove('recording');
    flashTX(false);
    pttStatusEl.textContent = 'MIC ERROR';
    setTimeout(() => { pttStatusEl.textContent = tapMode ? 'TAP TO TOGGLE' : 'HOLD TO TALK'; }, 2000);
  }
}

function stopRecording() {
  if (recState !== 'recording') return;
  clearTimeout(recTimer);
  recTimer = null;
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    mediaRecorder.stop();
    mediaRecorder.stream.getTracks().forEach(t => t.stop());
  }
}

async function onRecorderStop() {
  recState = 'sending';
  pttEl.classList.remove('recording');
  pttStatusEl.textContent = 'SENDING…';

  const blob = new Blob(recChunks, { type: recMime });
  recChunks  = [];

  // Duration estimate from blob size; recorder gives us actual timing via
  // the timestamps but we just approximate from recording start.
  const durationMs = mediaRecorder._startTime
    ? Date.now() - mediaRecorder._startTime
    : 1000;

  try {
    await uploadClip(blob, durationMs);
    if (audioUnlocked) {
      const ctx = initAudio();
      await playRogerBeep(ctx);
    }
  } catch (err) {
    console.warn('Upload error:', err);
    showToast('Upload failed');
  }

  flashTX(false);
  recState = 'idle';
  pttStatusEl.textContent = tapMode ? 'TAP TO TOGGLE' : 'HOLD TO TALK';
}

function chooseMime() {
  const candidates = [
    'audio/webm;codecs=opus',
    'audio/webm',
    'audio/ogg;codecs=opus',
    'audio/mp4',
  ];
  for (const m of candidates) {
    if (MediaRecorder.isTypeSupported(m)) return m;
  }
  return '';
}

// ── Upload ────────────────────────────────────────────────────────────────────
async function uploadClip(blob, durationMs) {
  const form = new FormData();
  form.append('audio',       blob, 'clip.' + mimeToExt(recMime));
  form.append('channel',     channel);
  form.append('rider_id',    riderId || 'anon-' + Math.random().toString(36).slice(2));
  form.append('handle',      handle);
  form.append('duration_ms', String(Math.round(durationMs)));
  if (position) {
    form.append('lat', String(position.lat));
    form.append('lon', String(position.lon));
  }

  const resp = await fetch('/api/clips', { method: 'POST', body: form });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || resp.statusText);
  }
  return resp.json();
}

function mimeToExt(mime) {
  if (mime.includes('webm')) return 'webm';
  if (mime.includes('mp4'))  return 'mp4';
  if (mime.includes('ogg'))  return 'ogg';
  return 'bin';
}

// ── Map drawer ────────────────────────────────────────────────────────────────
let mapOpen = false;
let mapInited = false;

function setupMapDrawer() {
  mapHandleEl?.addEventListener('click', toggleMapDrawer);
}

function toggleMapDrawer() {
  mapOpen = !mapOpen;
  mapDrawerEl.classList.toggle('open', mapOpen);
  // Toggle the map-open class on #app so CSS docks the PTT to a corner
  // while the drawer is open (Bug 2 fix: PTT was covering the map centre).
  document.getElementById('app')?.classList.toggle('map-open', mapOpen);
  if (mapOpen && !mapInited) {
    // Leaflet needs a visible element to initialize
    mapInited = true;
    setTimeout(() => window.dispatchEvent(new Event('resize')), 350);
  }
}

// ── Proximity ghost warning callback ─────────────────────────────────────────
function onGhostWarning(ghost) {
  // map.js calls this when the rider enters 300 m of a severity ≥2 ghost.
  const warnEl = document.getElementById('proximity-warn');
  if (!warnEl) return;
  warnEl.textContent = `⚠ ${ghost.summary || ghost.type} ahead`;
  warnEl.classList.add('visible');
  setTimeout(() => warnEl.classList.remove('visible'), 5000);
}

// ── Toast utility ─────────────────────────────────────────────────────────────
function showToast(msg, ms = 3000) {
  toastEl.textContent = msg;
  toastEl.classList.add('visible');
  setTimeout(() => toastEl.classList.remove('visible'), ms);
}

// ── Media Session API (headset button) ────────────────────────────────────────
function setupMediaSession() {
  if (!('mediaSession' in navigator)) return;

  navigator.mediaSession.metadata = new MediaMetadata({
    title: 'Ghost Rider CB',
    artist: `Channel ${channel}`,
    album: handle,
  });

  // "play" = start PTT, "pause" = stop PTT
  navigator.mediaSession.setActionHandler('play', () => {
    if (recState === 'idle') startRecording();
  });
  navigator.mediaSession.setActionHandler('pause', () => {
    if (recState === 'recording') stopRecording();
  });
  // Single-press on many headsets fires 'nexttrack'
  navigator.mediaSession.setActionHandler('nexttrack', () => {
    if (recState === 'idle')      startRecording();
    else if (recState === 'recording') stopRecording();
  });
}

// ── Init ──────────────────────────────────────────────────────────────────────
populateLangPicker();
checkOnboarding();
