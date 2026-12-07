/* Value Screener service worker.
   - precaches the app shell (HTML, manifest, icons)
   - rankings / volume / history / sim (.json or .enc) and app.enc: network-first (cache only when the network is unreachable, flagged X-SW-Cache)
   - navigations: network-first, falling back to cached shell (offline)
   - /api/* and ?probe requests: network only */
const VERSION = 'vs-shell-v15';
const DATA_CACHE = 'vs-data-v2';
const SHELL = ['./', './index.html', './manifest.webmanifest', './icons/icon-192.png',
               './icons/icon-512.png', './icons/icon-maskable-512.png', './icons/apple-touch-icon.png', './icons/favicon-32.png'];
// plaintext names (box server) and encrypted names (password-protected Pages build); whichever exists is cached
const DATA = ['./app.enc', './rankings.enc', './volume.enc', './sim.enc', './rankings.json', './volume.json', './sim.json'];

self.addEventListener('install', (e) => {
  e.waitUntil((async () => {
    const c = await caches.open(VERSION);
    await c.addAll(SHELL);
    const d = await caches.open(DATA_CACHE);
    await Promise.all(DATA.map(u => fetch(u, {cache: 'no-store'}).then(r => r.ok && d.put(u, r)).catch(() => {})));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (![VERSION, DATA_CACHE].includes(k)) await caches.delete(k);
    await self.clients.claim();
  })());
});

/* Data files are NETWORK-FIRST: always try the network (cache-busted, never the HTTP cache). Only when the
   network is truly unreachable (or errors) do we serve the last good copy, marked with X-SW-Cache so the page
   can show "Offline". (v7/v8 served cache first and a body-reuse race made the refresh step throw, so the
   cache was never updated and the page said Offline forever.) */
function timeout(ms) { return new Promise((_, rej) => setTimeout(() => rej(new Error('timeout')), ms)); }

async function networkFirst(req) {
  const cache = await caches.open(DATA_CACHE);
  const key = new URL(req.url); key.search = '';
  try {
    const bust = new URL(req.url); bust.searchParams.set('_', Date.now());
    const res = await Promise.race([fetch(bust.href, {cache: 'no-store'}), timeout(12000)]);
    if (!res.ok) throw new Error('http ' + res.status);
    await cache.put(key.href, res.clone());
    return res;
  } catch (e) {
    const cached = await cache.match(key.href);
    if (cached) {
      const h = new Headers(cached.headers); h.set('X-SW-Cache', '1');
      return new Response(await cached.blob(), {status: 200, headers: h});
    }
    return new Response(JSON.stringify({error: 'offline'}), {status: 503, headers: {'Content-Type': 'application/json', 'X-SW-Cache': '1'}});
  }
}

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.includes('/api/') || url.searchParams.has('probe')) return; // network only
  if (/\/(rankings|volume|history|sim)\.(json|enc)$|\/app\.enc$/.test(url.pathname)) {
    event.respondWith(networkFirst(req));
    return;
  }
  if (req.mode === 'navigate') {
    event.respondWith((async () => {
      try {
        const res = await fetch(req.url, {cache: 'no-cache'});
        if (res.ok && (url.pathname.endsWith('index.html') || url.pathname.endsWith('/'))) {
          (await caches.open(VERSION)).put('./index.html', res.clone());
        }
        return res;
      } catch (e) {
        const c = await caches.open(VERSION);
        return (await c.match(req, {ignoreSearch: true})) || (await c.match('./index.html'));
      }
    })());
    return;
  }
  event.respondWith(caches.match(req, {ignoreSearch: true}).then(r => r || fetch(req).then(res => {
    if (res.ok) { const copy = res.clone(); caches.open(VERSION).then(c => c.put(req, copy)); }
    return res;
  })));
});
