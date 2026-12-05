const SHELL = 'trade-dashboard-shell-v1'
const isAsset = (url) => url.origin === self.location.origin && (url.pathname.startsWith('/assets/') ||
  ['/realtime_core.wasm', '/manifest.webmanifest', '/pwa-192.png', '/pwa-512.png'].includes(url.pathname))

self.addEventListener('install', (event) => event.waitUntil(self.skipWaiting()))
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))

self.addEventListener('message', (event) => {
  if (event.data?.type !== 'CACHE_WORKSPACE_SHELL' || !Array.isArray(event.data.assets)) return
  const assets = event.data.assets.slice(0, 200).filter((url) => typeof url === 'string' && isAsset(new URL(url, self.location.origin)))
  event.waitUntil(caches.open(SHELL).then(async (cache) => {
    const response = await fetch(new URL('/', self.location.origin), { cache: 'reload' })
    if (response.ok && response.headers.get('content-type')?.includes('text/html')) await cache.put('/', response)
    await Promise.allSettled(assets.map((url) => cache.add(url)))
  }).catch(() => {}))
})

self.addEventListener('fetch', (event) => {
  const { request } = event
  const url = new URL(request.url)
  if (request.method !== 'GET' || url.origin !== self.location.origin) return
  if (request.mode === 'navigate' && url.pathname === '/') {
    event.respondWith((async () => {
      const response = await fetch(request).catch(() => null)
      if (response && response.status < 500) return response
      const cache = await caches.open(SHELL)
      return (await cache.match('/')) ?? response ?? Response.error()
    })())
  } else if (isAsset(url)) {
    event.respondWith(caches.open(SHELL).then(async (cache) => {
      const existing = await cache.match(request)
      if (existing) return existing
      const response = await fetch(request)
      if (response.ok && response.type === 'basic') await cache.put(request, response.clone())
      return response
    }))
  }
})
