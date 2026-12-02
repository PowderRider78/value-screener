/* Value Screener service worker.
   - precaches the app shell (HTML, manifest, icons)
   - rankings.json / volume.json / history.json: stale-while-revalidate, notifies pages when data changed
   - navigations: network-first, falling back to cached shell (offline)
   - /api/* and ?probe requests: network only */
const VERSION = 'vs-shell-v8';
const DATA_CACHE = 'vs-data-v1';
const SHELL = ['./', './index.html', './manifest.webmanifest', './icons/icon-192.png',
               './icons/icon-512.png', './icons/icon-maskable-512.png', './icons/apple-touch-icon.png', './icons/favicon-32.png'];
const DATA = ['./rankings.json', './volume.json', './history.json'];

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

async function notify(msg) {
  for (const c of await self.clients.matchAll({includeUncontrolled: true})) c.postMessage(msg);
}

async function staleWhileRevalidate(event, req) {
  const cache = await caches.open(DATA_CACHE);
  const key = new URL(req.url); key.search = '';
  const cached = await cache.match(key.href);
  const bust = new URL(req.url); bust.searchParams.set('_', Date.now());
  const network = fetch(bust.href, {cache: 'no-store'}).then(async (res) => {
    if (res.ok) {
      const fresh = res.clone();
      const changed = !cached || (await cached.clone().text()) !== (await res.clone().text());
      await cache.put(key.href, fresh);
      if (changed && cached) notify({type: 'data-updated', url: key.pathname});
    }
    return res;
  }).catch(() => { notify({type: 'network-failed', url: key.pathname}); return null; });
  if (cached) { event.waitUntil(network); return cached; }
  const res = await network;
  return res || new Response(JSON.stringify({error: 'offline'}), {status: 503, headers: {'Content-Type': 'application/json'}});
}

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.includes('/api/') || url.searchParams.has('probe')) return; // network only
  if (/\/(rankings|volume|history)\.json$/.test(url.pathname)) {
    event.respondWith(staleWhileRevalidate(event, req));
    return;
  }
  if (req.mode === 'navigate') {
    event.respondWith((async () => {
      try {
        const res = await fetch(req);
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
