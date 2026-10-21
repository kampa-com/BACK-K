const STATIC_CACHE = 'kampa-static-v2';
// v3: в v2 под /download/ осталась закешированная страница 404 — смена версии её удаляет.
const RUNTIME_CACHE = 'kampa-runtime-v3';
// Адреса, которые отдаёт сервер, а не приложение: файлы для скачивания, админка, медиа.
// Service worker их не трогает, иначе вместо файла показывалась страница приложения.
const SERVER_PATHS = ['/api/', '/download/', '/admin/', '/media/', '/static/', '/swagger/', '/redoc/', '/adminer'];

const APP_SHELL = ['/', '/index.html', '/manifest.webmanifest', '/logo.svg', '/favicon.svg', '/maskable-icon.svg'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE).then((cache) => cache.addAll(APP_SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => ![STATIC_CACHE, RUNTIME_CACHE].includes(key))
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') {
    return;
  }

  const requestUrl = new URL(event.request.url);

  // API — всегда свежий; файлы и служебные страницы сервера — мимо приложения.
  if (SERVER_PATHS.some((path) => requestUrl.pathname.startsWith(path))) {
    return;
  }

  if (event.request.mode === 'navigate') {
    event.respondWith(
      fetch(event.request)
        .then((response) => {
          // Кешируем только нормальные HTML-страницы: ошибка или файл в кеше потом
          // подменяли бы настоящий ответ при плохой связи.
          const isHtml = (response.headers.get('content-type') || '').includes('text/html');
          if (response.ok && isHtml) {
            const copy = response.clone();
            caches.open(RUNTIME_CACHE).then((cache) => cache.put(event.request, copy));
          }
          return response;
        })
        .catch(async () => {
          const cachedPage = await caches.match(event.request);
          return cachedPage || caches.match('/index.html');
        })
    );
    return;
  }

  if (requestUrl.origin !== self.location.origin) {
    return;
  }

  event.respondWith(
    caches.match(event.request).then((cached) => {
      if (cached) {
        return cached;
      }

      return fetch(event.request).then((response) => {
        if (!response || response.status !== 200 || response.type !== 'basic') {
          return response;
        }

        const copy = response.clone();
        caches.open(RUNTIME_CACHE).then((cache) => cache.put(event.request, copy));
        return response;
      });
    })
  );
});
