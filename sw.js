/* PoseXimi PWA v12: Korean Photobooth × Editorial Studio design refresh; API and uploaded photos are never cached. */
const VERSION = "poseximi-v17-router-aware-ai-20261206d";
const APP_FILES = [
  "./",
  "./index.html",
  "./manifest.webmanifest",
  "./sw.js",
  "./css/base.css",
  "./css/auth.css",
  "./css/layout.css",
  "./css/home.css",
  "./css/poses.css",
  "./css/camera.css",
  "./css/library.css",
  "./css/utilities.css",
  "./css/responsive.css",
  "./css/theme.css",
  "./css/pwa.css",
  "./css/enhancements.css",
  "./css/v31.css",
  "./css/appearance.css",
  "./css/icons.css",
  "./css/signup.css",
  "./css/update-20261030.css",
  "./css/theme-components.css",
  "./css/palette-feedback.css",
  "./css/ux-v8.css",
  "./css/design-tokens.css",
  "./css/ui-components-v9.css",
  "./css/experience-v9.css",
  "./css/experience-v10.css",
  "./css/v11-v6-elements.css",
  "./css/v12-integration.css",
  "./css/upload-validation.css",
  "./css/ai-integration.css",
  "./js/design-system/tokens.js",
  "./js/components/primitives.js",
  "./js/components/MainLayout.js",
  "./js/components/CreateSessionWizard.js",
  "./js/components/PoseCarousel.js",
  "./js/components/PoseDetailModal.js",
  "./js/components/CameraScreen.js",
  "./js/components/LoadingIndicators.js",
  "./js/icons.js",
  "./js/app.js",
  "./js/pwa.js",
  "./js/data.js",
  "./js/state.js",
  "./js/ui.js",
  "./js/art.js",
  "./js/views/shared.js",
  "./js/views/home.js",
  "./js/views/quick-guide.js",
  "./js/data/quick-guide.js",
  "./js/views/poses.js",
  "./js/views/capture.js",
  "./js/views/result.js",
  "./js/views/library.js",
  "./js/services/ai.js",
  "./js/services/images.js",
  "./js/services/input-photo-validation.js",
  "./js/services/storage.js",
  "./js/services/camera.js",
  "./js/services/auth.js",
  "./js/services/appearance.js",
  "./js/services/font-safety.js",
  "./js/services/pose-feedback.js",
  "./js/services/signup-validation.js",
  "./js/services/photo-title.js",
  "./js/services/session-state.js",
  "./js/views/appearance-picker.js",
  "./assets/style-casual.png",
  "./assets/style-fashion.png",
  "./assets/style-jojo.png",
  "./assets/guide/casual-1.webp",
  "./assets/guide/casual-2.webp",
  "./assets/guide/casual-3.webp",
  "./assets/guide/casual-4.webp",
  "./assets/guide/fashion-1.webp",
  "./assets/guide/fashion-2.webp",
  "./assets/guide/fashion-3.webp",
  "./assets/guide/fashion-4.webp",
  "./assets/guide/jojo-1.webp",
  "./assets/guide/jojo-2.webp",
  "./assets/guide/jojo-3.webp",
  "./assets/guide/jojo-4.webp",
  "./assets/poseximi-logo.png",
  "./assets/favicon.svg",
  "./assets/icon-192.png",
  "./assets/icon-512.png",
  "./assets/icon-maskable-512.png",
  "./assets/apple-touch-icon.png",
  "./assets/guide/cool-1.webp",
  "./assets/guide/cool-2.webp",
  "./assets/guide/cool-3.webp",
  "./assets/guide/cool-4.webp",
  "./assets/guide/funny-1.webp",
  "./assets/guide/funny-2.webp",
  "./assets/guide/funny-3.webp",
  "./assets/guide/funny-4.webp",
  "./assets/guide/sporty-1.webp",
  "./assets/guide/sporty-2.webp",
  "./assets/guide/sporty-3.webp",
  "./assets/guide/sporty-4.webp"
];
const paths = new Set(
  APP_FILES.map((file) => new URL(file, self.registration.scope).pathname),
);
self.addEventListener("install", (event) =>
  event.waitUntil(
    caches.open(VERSION).then((cache) => cache.addAll(APP_FILES)),
  ),
);
self.addEventListener("activate", (event) =>
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter(
            (k) =>
              (k.startsWith("poselab-") || k.startsWith("poseximi-")) &&
              k !== VERSION,
          )
          .map((k) => caches.delete(k)),
      );
      await self.clients.claim();
    })(),
  ),
);
self.addEventListener("message", (event) => {
  if (event.data?.type === "SKIP_WAITING") self.skipWaiting();
});
self.addEventListener("fetch", (event) => {
  const request = event.request,
    url = new URL(request.url);
  if (
    request.method !== "GET" ||
    url.origin !== self.location.origin ||
    url.pathname.includes("/api/")
  )
    return;
  if (request.mode !== "navigate" && !paths.has(url.pathname)) return;
  event.respondWith(
    (async () => {
      const cache = await caches.open(VERSION);
      try {
        const response = await fetch(request);
        if (response.ok) cache.put(request, response.clone()).catch(() => {});
        return response;
      } catch {
        const saved = await cache.match(request, { ignoreSearch: true });
        return (
          saved ||
          (request.mode === "navigate"
            ? await cache.match("./index.html")
            : Response.error())
        );
      }
    })(),
  );
});
