/* Kora Terminal service worker: makes the hub installable and keeps an offline page.
   Pages and API calls always go to the network (live trading data must never be stale);
   only static assets are cached. */
const CACHE = 'kora-static-v2';   // bump on breaking static changes; old caches are deleted on activate
self.addEventListener('install', (e) => { self.skipWaiting(); });
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches['delete'](k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.origin !== location.origin) return;
  if (u.pathname.startsWith('/static/')) {
    e.respondWith(caches.open(CACHE).then(async (c) => {   // network first, so updates always arrive; cache only when offline
      try {
        const r = await fetch(e.request);
        if (r.ok) c.put(e.request, r.clone());
        return r;
      } catch (err) {
        const hit = await c.match(e.request);
        if (hit) return hit;
        throw err;
      }
    }));
    return;
  }
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(() => new Response(
      '<!doctype html><meta name="viewport" content="width=device-width"><body style="background:#0b0d0c;color:#e8ece9;font:16px system-ui;padding:40px">' +
      '<h2>Kora is out of reach</h2><p>No connection to the server right now. Check your signal and pull to refresh.</p>',
      { headers: { 'Content-Type': 'text/html' } })));
  }
});
