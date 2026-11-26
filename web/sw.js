/**
 * sw.js — Ghost Rider CB service worker
 *
 * Strategy:
 *   • App shell (HTML, CSS, JS, icons, manifest): cache-first after first load,
 *     but use network-first for the main HTML document so deploys show up
 *     without users having to clear their cache manually.
 *   • /api/*, /ws, /clips/*: always network-only — never cache voice clips,
 *     API responses, or WebSocket upgrade requests.
 *   • CDN resources (Leaflet): cache-first with a long TTL so the map works
 *     when the rider has spotty connectivity.
 *
 * Cache versioning: bump SHELL_VERSION when deploying a new app shell.
 * The activate handler deletes every cache whose name is not in KNOWN_CACHES.
 */

const SHELL_VERSION = 'v1';
const SHELL_CACHE   = `ghost-shell-${SHELL_VERSION}`;
const CDN_CACHE     = `ghost-cdn-${SHELL_VERSION}`;

const KNOWN_CACHES  = [SHELL_CACHE, CDN_CACHE];

// Files that form the app shell — installed during the install event.
const SHELL_FILES = [
  '/',
  '/style.css',
  '/app.js',
  '/radio.js',
  '/map.js',
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/maskable-512.png',
  '/icons/icon.svg',
];

// CDN origins we are willing to cache (Leaflet tiles excluded — too many URLs).
const CDN_JS_ORIGINS = [
  'https://unpkg.com',
];


// ── Install: pre-cache the app shell ─────────────────────────────────────────

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(SHELL_CACHE)
      .then(cache => cache.addAll(SHELL_FILES))
      // Skip waiting so the new SW activates without an extra page reload.
      .then(() => self.skipWaiting())
  );
});


// ── Activate: evict old caches ────────────────────────────────────────────────

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(names =>
      Promise.all(
        names
          .filter(name => !KNOWN_CACHES.includes(name))
          .map(name => caches.delete(name))
      )
    ).then(() => self.clients.claim())
  );
});


// ── Fetch: route requests ─────────────────────────────────────────────────────

self.addEventListener('fetch', event => {
  const { request } = event;
  const url = new URL(request.url);

  // 1. Never intercept non-GET methods (POST clips, WebSocket upgrade).
  if (request.method !== 'GET') return;

  // 2. Never cache API responses, voice clips, or WebSocket upgrades.
  //    WebSocket upgrade requests arrive with mode 'websocket'.
  if (
    url.pathname.startsWith('/api/') ||
    url.pathname.startsWith('/clips/') ||
    url.pathname === '/ws' ||
    request.mode === 'websocket'
  ) {
    return;  // let the browser handle it normally
  }

  // 3. CDN assets (Leaflet JS/CSS) — cache-first, fill on miss.
  if (CDN_JS_ORIGINS.some(origin => url.href.startsWith(origin))) {
    event.respondWith(cdnFirst(request));
    return;
  }

  // 4. Main HTML document — network-first so new deploys surface immediately.
  //    Fall back to cache when offline.
  if (request.destination === 'document' || url.pathname === '/') {
    event.respondWith(networkFirstHtml(request));
    return;
  }

  // 5. Everything else in our own origin (CSS, JS, icons, manifest) — cache-first.
  if (url.origin === self.location.origin) {
    event.respondWith(shellFirst(request));
    return;
  }
});


// ── Strategies ────────────────────────────────────────────────────────────────

/**
 * Network-first for HTML: try to fetch a fresh copy, store it, fall back to
 * the cached version if the network fails.
 */
async function networkFirstHtml(request) {
  const cache = await caches.open(SHELL_CACHE);
  try {
    const fresh = await fetch(request);
    if (fresh.ok) cache.put(request, fresh.clone());
    return fresh;
  } catch {
    const cached = await cache.match(request);
    return cached || Response.error();
  }
}

/**
 * Cache-first for app shell assets: return the cached copy immediately,
 * update the cache in the background if a network response arrives.
 */
async function shellFirst(request) {
  const cache  = await caches.open(SHELL_CACHE);
  const cached = await cache.match(request);
  if (cached) {
    // Revalidate in the background so the next load gets the freshest copy.
    fetch(request).then(fresh => { if (fresh.ok) cache.put(request, fresh); }).catch(() => {});
    return cached;
  }
  // Cache miss — fetch, store, and return.
  try {
    const fresh = await fetch(request);
    if (fresh.ok) cache.put(request, fresh.clone());
    return fresh;
  } catch {
    return Response.error();
  }
}

/**
 * Cache-first for CDN resources (Leaflet): these never change for a given URL
 * (they are version-pinned), so we can serve from cache indefinitely.
 */
async function cdnFirst(request) {
  const cache  = await caches.open(CDN_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  try {
    const fresh = await fetch(request);
    if (fresh.ok) cache.put(request, fresh.clone());
    return fresh;
  } catch {
    return Response.error();
  }
}
