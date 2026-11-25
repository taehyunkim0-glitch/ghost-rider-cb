/**
 * radio.js — Web Audio synthesiser for Ghost Rider CB.
 *
 * All sounds are generated procedurally; no audio files are loaded.
 *
 * Exports:
 *   initAudio()          → AudioContext (call on first user gesture)
 *   playSquelch(ctx)     → Promise  (short band-passed noise burst opening)
 *   playStatic(ctx)      → { stop() }  (continuous static bed while channel opens)
 *   playRogerBeep(ctx)   → Promise  (two-tone confirmation beep)
 *   playProximityTone(ctx) → Promise (rising tone used for ghost proximity warning)
 */

/** @returns {AudioContext} */
export function initAudio() {
  // Reuse a single AudioContext — browsers allow at most ~6 per page.
  if (!initAudio._ctx) {
    initAudio._ctx = new (window.AudioContext || window.webkitAudioContext)();
  }
  if (initAudio._ctx.state === 'suspended') {
    initAudio._ctx.resume();
  }
  return initAudio._ctx;
}

// ── Shared noise buffer ──────────────────────────────────────────────────────
// White noise is expensive to generate repeatedly; create it once per context.
function _noiseBuffer(ctx) {
  if (_noiseBuffer._buf && _noiseBuffer._ctx === ctx) return _noiseBuffer._buf;
  const sr    = ctx.sampleRate;
  const secs  = 2;                       // 2-second loop is enough for all uses
  const buf   = ctx.createBuffer(1, sr * secs, sr);
  const data  = buf.getChannelData(0);
  for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
  _noiseBuffer._buf = buf;
  _noiseBuffer._ctx = ctx;
  return buf;
}

// ── Squelch: 60 ms band-passed noise burst ──────────────────────────────────
/**
 * Squelch pop — the characteristic "click" when a CB channel opens.
 * Band-pass centred at 1200 Hz with Q=4; amplitude envelope: quick attack, fade.
 * @param {AudioContext} ctx
 * @returns {Promise<void>} resolves when the burst finishes
 */
export function playSquelch(ctx) {
  return new Promise(resolve => {
    const now  = ctx.currentTime;
    const dur  = 0.06;

    const src  = ctx.createBufferSource();
    src.buffer = _noiseBuffer(ctx);
    src.loop   = true;

    const bp   = ctx.createBiquadFilter();
    bp.type    = 'bandpass';
    bp.frequency.value = 1200;
    bp.Q.value = 4;

    const gain = ctx.createGain();
    gain.gain.setValueAtTime(0, now);
    gain.gain.linearRampToValueAtTime(0.6, now + 0.005);
    gain.gain.exponentialRampToValueAtTime(0.001, now + dur);

    src.connect(bp);
    bp.connect(gain);
    gain.connect(ctx.destination);

    src.start(now);
    src.stop(now + dur + 0.01);
    src.onended = resolve;
  });
}

// ── Static bed: continuous crackle played while audio plays ─────────────────
/**
 * Returns a handle with a stop() method.  The static sits quietly at a low
 * level under incoming clips to reinforce the walkie-talkie feel.
 * @param {AudioContext} ctx
 * @returns {{ stop: () => void }}
 */
export function playStatic(ctx) {
  const src  = ctx.createBufferSource();
  src.buffer = _noiseBuffer(ctx);
  src.loop   = true;

  const lp   = ctx.createBiquadFilter();
  lp.type    = 'lowpass';
  lp.frequency.value = 3400;   // telephone band

  const hp   = ctx.createBiquadFilter();
  hp.type    = 'highpass';
  hp.frequency.value = 300;

  const gain = ctx.createGain();
  gain.gain.value = 0.04;      // very quiet bed

  src.connect(hp);
  hp.connect(lp);
  lp.connect(gain);
  gain.connect(ctx.destination);

  src.start();

  return {
    stop() {
      try {
        const now = ctx.currentTime;
        gain.gain.setValueAtTime(gain.gain.value, now);
        gain.gain.linearRampToValueAtTime(0, now + 0.05);
        src.stop(now + 0.06);
      } catch { /* already stopped */ }
    }
  };
}

// ── Roger beep: two short sine tones ────────────────────────────────────────
/**
 * Classic CB "over and out" roger beep: 1200 Hz then 800 Hz, 80 ms each.
 * @param {AudioContext} ctx
 * @returns {Promise<void>}
 */
export function playRogerBeep(ctx) {
  return new Promise(resolve => {
    const now = ctx.currentTime;

    function tone(freq, start, dur) {
      const osc  = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type   = 'sine';
      osc.frequency.value = freq;

      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(0.3, start + 0.005);
      gain.gain.setValueAtTime(0.3, start + dur - 0.01);
      gain.gain.linearRampToValueAtTime(0, start + dur);

      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(start);
      osc.stop(start + dur + 0.01);
      return osc;
    }

    const osc2 = tone(800, now + 0.09, 0.08);
    tone(1200, now, 0.08);
    osc2.onended = resolve;
  });
}

// ── Proximity warning tone: rising arpeggio ──────────────────────────────────
/**
 * Short spooky rising-third arpeggio to alert the rider to a nearby ghost.
 * Uses sine + sawtooth mix for an eerie quality.
 * @param {AudioContext} ctx
 * @returns {Promise<void>}
 */
export function playProximityTone(ctx) {
  return new Promise(resolve => {
    const now   = ctx.currentTime;
    const freqs = [220, 277, 330, 415];   // Am arpeggio (spooky minor)
    let last;

    freqs.forEach((freq, i) => {
      const start = now + i * 0.09;
      const dur   = 0.1;

      const osc  = ctx.createOscillator();
      osc.type   = 'sawtooth';
      osc.frequency.value = freq;

      const gain = ctx.createGain();
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(0.18, start + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.001, start + dur);

      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(start);
      osc.stop(start + dur + 0.01);
      if (i === freqs.length - 1) last = osc;
    });

    if (last) last.onended = resolve;
    else resolve();
  });
}
