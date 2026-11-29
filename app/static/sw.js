const CACHE_NAME = 'expense-tracker-v9';
const OFFLINE_URL = '/offline';
const STATIC_ASSETS = [
  OFFLINE_URL,
  '/static/style.css',
  '/static/manifest.json',
  '/static/pwa.js',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/apple-touch-icon.png'
];

// Sensitive paths that must NEVER be cached
const SENSITIVE_PREFIXES = [
  '/api/',
  '/login',
  '/register',
  '/logout',
  '/guest/',
  '/admin',
  '/profile',
  '/health'
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(cache => cache.addAll(STATIC_ASSETS))
  );
  self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(names => Promise.all(
        names.filter(name => name !== CACHE_NAME).map(name => caches.delete(name))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') {
    return;
  }

  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) {
    return;
  }

  // Never cache API calls, auth routes, admin, or private endpoints
  if (SENSITIVE_PREFIXES.some(prefix => url.pathname.startsWith(prefix))) {
    return;
  }

  // Navigation requests: network-only (never cache authenticated HTML),
  // falling back to the unauthenticated /offline page when offline.
  if (event.request.mode === 'navigate') {
    event.respondWith(
      fetch(event.request).catch(() => caches.match(OFFLINE_URL))
    );
    return;
  }

  // Static assets: network-first so updated CSS/JS always loads when online
  if (url.pathname.startsWith('/static/')) {
    event.respondWith(
      fetch(event.request)
        .then(resp => {
          if (resp && resp.status === 200 && resp.type === 'basic') {
            const clone = resp.clone();
            caches.open(CACHE_NAME).then(cache => cache.put(event.request, clone));
          }
          return resp;
        })
        .catch(() => caches.match(event.request))
    );
  }
});
