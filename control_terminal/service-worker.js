const CACHE_NAME = "tennis-rover-terminal-v30";
const APP_SHELL = [
  "./",
  "./index.html",
  "./styles.css",
  "./console-light.css",
  "./manifest.webmanifest",
  "./icons/app-icon.svg",
  "./icons/placement.png",
  "./src/app.js",
  "./src/protocol.js",
  "./src/state.js",
  "./src/transport.js",
  "./src/video.js",
  "./src/overlay.js",
  "./src/layout.js",
  "./src/external-camera.js",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(APP_SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(
      keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)),
    )),
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  if (new URL(event.request.url).pathname.startsWith("/external-camera/")) return;
  if (event.request.method !== "GET") {
    return;
  }
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        const copy = response.clone();
        caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
        return response;
      })
      .catch(() => caches.match(event.request)),
  );
});
