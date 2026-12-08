/** Regression checks for the 5 UI/UX bug fixes. */
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (p) => fs.readFileSync(resolve(root, p), "utf8");

// Mock minimal browser globals for session-state & view components
const sessionMap = new Map();
globalThis.sessionStorage = {
  getItem: (k) => sessionMap.get(k) ?? null,
  setItem: (k, v) => sessionMap.set(k, String(v)),
  removeItem: (k) => sessionMap.delete(k),
};

const { state } = await import("../js/state.js");
const { CreateSessionWizard } = await import("../js/components/CreateSessionWizard.js");
const { PoseCarousel } = await import("../js/components/PoseCarousel.js");
const { LoadingVideo } = await import("../js/components/LoadingIndicators.js");
const { CameraScreen } = await import("../js/components/CameraScreen.js");
const { renderResult } = await import("../js/views/result.js");
const { renderLibrary } = await import("../js/views/library.js");
const { createRequestHandler } = await import("../backend/http-app.mjs");
const {
  buildUrlHash,
  parseUrlHash,
  saveSessionState,
  loadSessionState,
  clearSessionState,
} = await import("../js/services/session-state.js");

let count = 0;
function check(name, fn) {
  fn();
  count++;
  console.log(`PASS ${count}. ${name}`);
}

// 1. Appearance controls removed; font locked to Be Vietnam Pro and palette locked to Pink Rose
check("appearance button and picker are removed, and design tokens lock Be Vietnam Pro + rose", () => {
  const appJs = read("js/app.js");
  const indexHtml = read("index.html");
  const tokensCss = read("css/design-tokens.css");
  assert.doesNotMatch(indexHtml, /id="appearanceBtn"/);
  assert.doesNotMatch(appJs, /appearanceBtn|appearance-picker|font-safety/);
  assert.match(tokensCss, /--px-font-body:\s*"Be Vietnam Pro"/);
  assert.match(tokensCss, /--px-font-display:\s*"Be Vietnam Pro"/);
});

// 2. AI suggestion loading state shows skeleton cards + centered overlay + cancel button
check("PoseCarousel renders skeleton cards, centered overlay, and cancel action while analyzing", () => {
  state.people = 2;
  state.style = "Casual";
  state.backgroundPhoto = "data:image/png;base64,AA==";
  state.groupPhoto = "data:image/png;base64,AA==";
  state.aiValidation = {
    background: { valid: true },
    group: { valid: true, validatedPeopleCount: 2 },
  };
  state.analyzing = true;
  state.recommendationsReady = true;

  const html = PoseCarousel();
  assert.match(html, /px-pose-loading-stage/);
  assert.equal((html.match(/class="px-carousel-card is-skeleton"/g) || []).length, 6);
  assert.match(html, /px-ai-loading-overlay/);
  assert.match(html, /<video[^>]+class="px-loading-video"[^>]+src="assets\/loading%20vid\.mp4"/);
  assert.match(html, /<video[^>]+autoplay[^>]+loop[^>]+muted[^>]+playsinline/s);
  assert.match(html, /px-thinking-title/);
  assert.match(html, /id="poseThinkingText"[^>]*class="px-thinking-status"/);
  assert.doesNotMatch(html, /ai-progress-track/);
  assert.match(html, /data-action="cancel-suggestions"/);
  assert.doesNotMatch(html, /pose-svg/);

  state.analyzing = false;
});

// 2b. PoseCarousel shows 6 poses initially + "Xem thêm" button (+3 per click, max 2 clicks = 12)
check("PoseCarousel shows 6 poses initially and expands 6 -> 9 -> 12 with max 2 load-more clicks", () => {
  state.people = 2;
  state.style = "Casual";
  state.backgroundPhoto = "data:image/png;base64,AA==";
  state.groupPhoto = "data:image/png;base64,AA==";
  state.aiValidation = {
    background: { valid: true },
    group: { valid: true, validatedPeopleCount: 2 },
  };
  state.analyzing = false;
  state.recommendationsReady = true;
  state.aiCandidates = Array.from({ length: 12 }, (_, i) => ({
    id: `pose-${i + 1}`,
    filename: `pose-${i + 1}.jpg`,
    title: `Pose ${i + 1}`,
    description: `Desc ${i + 1}`,
    previewUrl: "data:image/png;base64,AA==",
    variant: i % 6,
  }));

  state.aiPreviewByPose = {};
  state.aiPreviewStatusByPose = {};
  state.poseLoadMoreClicks = 0;
  for (let i = 0; i < 12; i++) {
    state.aiPreviewByPose[`pose-${i + 1}`] = "data:image/png;base64,AA==";
    state.aiPreviewStatusByPose[`pose-${i + 1}`] = "done";
  }
  let html = PoseCarousel();
  assert.equal((html.match(/class="px-carousel-card /g) || []).length, 6);
  assert.match(html, /data-action="load-more-poses"[^>]*>Xem thêm 3 pose \(còn 2 lượt\)/);

  state.poseLoadMoreClicks = 1;
  html = PoseCarousel();
  assert.equal((html.match(/class="px-carousel-card /g) || []).length, 9);
  assert.match(html, /data-action="load-more-poses"[^>]*>Xem thêm 3 pose \(còn 1 lượt\)/);

  state.poseLoadMoreClicks = 2;
  html = PoseCarousel();
  assert.equal((html.match(/class="px-carousel-card /g) || []).length, 12);
  assert.doesNotMatch(html, /data-action="load-more-poses"/);

  state.poseLoadMoreClicks = 0;
  state.aiCandidates = [];
  state.aiPreviewByPose = {};
  state.aiPreviewStatusByPose = {};
});

// 2c. PoseCarousel renders completed preview cards alongside PortraitOutlineLoader placeholders while sequential generation continues
check("PoseCarousel shows ready preview image for card 1 and upload loader animation for pending cards", () => {
  state.people = 2;
  state.style = "Casual";
  state.backgroundPhoto = "data:image/png;base64,AA==";
  state.groupPhoto = "data:image/png;base64,AA==";
  state.aiValidation = {
    background: { valid: true },
    group: { valid: true, validatedPeopleCount: 2 },
  };
  state.analyzing = false;
  state.recommendationsReady = true;
  state.aiCandidates = Array.from({ length: 6 }, (_, i) => ({
    id: `seq-${i + 1}`,
    filename: `seq-${i + 1}.jpg`,
    title: `Pose ${i + 1}`,
    description: `Desc ${i + 1}`,
    previewUrl: null,
    variant: i % 6,
  }));
  state.aiPreviewByPose = { "seq-1": "data:image/jpeg;base64,AA==" };
  state.aiPreviewStatusByPose = {
    "seq-1": "done",
    "seq-2": "loading",
    "seq-3": "pending",
    "seq-4": "pending",
    "seq-5": "pending",
    "seq-6": "pending",
  };
  const html = PoseCarousel();
  assert.equal((html.match(/px-pose-real-img/g) || []).length, 1);
  assert.equal((html.match(/px-pose-generating-slot/g) || []).length, 5);
  assert.equal((html.match(/px-portrait-loader-upload/g) || []).length, 5);
  state.aiCandidates = [];
  state.aiPreviewByPose = {};
  state.aiPreviewStatusByPose = {};
});

// 3. Similarity loading box has pulse/shimmer visual indicators
check("result similarity loading box includes pulse dot, badge pulse, and shimmer track", () => {
  state.poseId = "duo-side";
  state.capturedPhoto = "data:image/jpeg;base64,AA==";
  state.similarityLoading = true;
  state.similarityResult = null;

  const html = renderResult();
  assert.match(html, /px-similarity-box is-loading/);
  assert.match(html, /px-portrait-loader-similarity/);
  assert.match(html, /class="px-portrait-loader"/);
  assert.equal((html.match(/<path pathLength="360"/g) || []).length, 15);
  assert.doesNotMatch(html, /px-analyzing-image/);
  assert.match(html, /px-ai-pulse-dot/);
  assert.match(html, /px-ai-badge-pulse/);
  assert.match(html, /px-ai-shimmer-track/);

  state.similarityLoading = false;
});

// 3b. Upload validation loading state uses the same AI pulse/shimmer classes
check("CreateSessionWizard upload loading state uses synchronized AI pulse and shimmer classes", () => {
  state.wizardStep = 3;
  state.backgroundPhoto = "data:image/png;base64,AA==";
  state.isUploading.background = true;
  const html = CreateSessionWizard();
  assert.match(html, /px-upload-analyzing-overlay/);
  assert.match(html, /px-portrait-loader-upload/);
  assert.match(html, /class="px-portrait-loader"/);
  assert.equal((html.match(/<path pathLength="360"/g) || []).length, 15);
  assert.doesNotMatch(html, /px-analyzing-image/);
  assert.match(html, /px-demo-image-tag-loading/);
  assert.match(html, /px-demo-result-loading/);
  assert.match(html, /px-ai-pulse-dot/);
  assert.match(html, /px-ai-badge-pulse/);
  assert.match(html, /px-ai-shimmer-track/);
  assert.match(html, /px-demo-summary is-loading/);
  state.isUploading.background = false;
  state.wizardStep = 1;
});

// 4. Image framing CSS uses object-fit: contain instead of cropping faces/feet
check("pose cards, detail modal, camera PIP, result, and library use object-fit: contain", () => {
  const aiCss = read("css/ai-integration.css");
  const v9Css = read("css/experience-v9.css");
  const v10Css = read("css/experience-v10.css");
  const utilCss = read("css/utilities.css");
  const libCss = read("css/library.css");

  assert.match(aiCss, /\.px-pose-real-img\s*\{[^}]*object-fit:\s*contain;/s);
  assert.match(aiCss, /\.ai-preview-image\s*\{[^}]*object-fit:\s*contain;/s);
  assert.match(v9Css, /\.px-pose-photo\s*\{[^}]*aspect-ratio:\s*3\/4;/s);
  assert.match(v9Css, /\.px-pose-photo \.pose-illustration\s*\{[^}]*object-fit:\s*contain;/s);
  assert.match(v9Css, /\.px-detail-art img\s*\{[^}]*object-fit:\s*contain;/s);
  assert.match(v9Css, /\.px-upload-art img\s*\{[^}]*object-fit:\s*contain;/s);
  assert.match(v10Css, /\.px-pose-note-image\s*\{[^}]*aspect-ratio:\s*3\/4;/s);
  assert.match(v10Css, /\.px-pose-note-image \.pose-illustration\s*\{[^}]*object-fit:\s*contain;/s);
  assert.match(utilCss, /\.modal-image-grid img\s*\{[^}]*object-fit:\s*contain;/s);
  assert.match(libCss, /\.result-photos img\s*\{[^}]*object-fit:\s*contain;/s);
  assert.match(libCss, /\.album-thumbs img\s*\{[^}]*object-fit:\s*contain;/s);
});

// 5. Session state persistence & URL hash parsing across refresh
check("URL hash builder/parser handles all studio pages and wizard steps", () => {
  assert.equal(buildUrlHash("home", 1), "#home");
  assert.equal(buildUrlHash("home", 3), "#home/step-3");
  assert.equal(buildUrlHash("library"), "#library");
  assert.deepEqual(parseUrlHash("#home/step-2"), { page: "home", wizardStep: 2 });
  assert.deepEqual(parseUrlHash("#poses"), { page: "poses", wizardStep: null });
  assert.deepEqual(parseUrlHash("#library"), { page: "library", wizardStep: null });
  assert.equal(parseUrlHash("#invalid"), null);
});

await (async () => {
  state.page = "library";
  state.wizardStep = 3;
  state.people = 4;
  state.style = "JoJo";
  state.libraryFilter = "JoJo";
  saveSessionState("user-123", state, { syncMedia: false });

  const restored = await loadSessionState("user-123");
  assert.equal(restored.page, "library");
  assert.equal(restored.wizardStep, 3);
  assert.equal(restored.people, 4);
  assert.equal(restored.style, "JoJo");
  assert.equal(restored.libraryFilter, "JoJo");

  const wrongOwner = await loadSessionState("other-user");
  assert.equal(wrongOwner, null);

  await clearSessionState("user-123");
  assert.equal(await loadSessionState("user-123"), null);
  count++;
  console.log(`PASS ${count}. session state saves, restores per-owner, and clears cleanly`);
})();

// 6. Image generation modal uses looping LoadingVideo + backend serves MP4 with Range support
check("ui.js loadingModal embeds looping LoadingVideo component and thinking text without progress bar", () => {
  const uiJs = read("js/ui.js");
  assert.match(uiJs, /LoadingVideo\(/);
  assert.match(uiJs, /px-thinking-title/);
  assert.match(uiJs, /px-thinking-status/);
  assert.doesNotMatch(uiJs, /ai-progress-track/);
  const videoHtml = LoadingVideo({ className: "px-loading-video-modal", label: "Generating" });
  assert.match(videoHtml, /src="assets\/loading%20vid\.mp4"/);
  assert.match(videoHtml, /\bloop\b/);
  assert.match(videoHtml, /\bautoplay\b/);
  assert.match(videoHtml, /\bmuted\b/);
  assert.match(videoHtml, /\bplaysinline\b/);
});

await (async () => {
  const server = http.createServer(
    createRequestHandler({
      pool: { query: async () => ({ rows: [{ one: 1 }] }) },
      auth: async (_req, res) => { res.statusCode = 204; res.end(); },
      ai: async (_req, res) => { res.statusCode = 204; res.end(); },
    }),
  );
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    const head = await fetch(`${base}/assets/loading%20vid.mp4`, { method: "HEAD" });
    assert.equal(head.status, 200);
    assert.equal(head.headers.get("content-type"), "video/mp4");
    assert.equal(head.headers.get("accept-ranges"), "bytes");
    assert.equal(head.headers.get("cache-control"), "public, max-age=3600");

    const jsHead = await fetch(`${base}/js/app.js`, { method: "HEAD" });
    assert.equal(jsHead.status, 200);
    assert.equal(jsHead.headers.get("cache-control"), "no-cache");

    const cssHead = await fetch(`${base}/css/ai-integration.css`, { method: "HEAD" });
    assert.equal(cssHead.status, 200);
    assert.equal(cssHead.headers.get("cache-control"), "no-cache");

    const partial = await fetch(`${base}/assets/loading%20vid.mp4`, {
      headers: { Range: "bytes=0-1023" },
    });
    assert.equal(partial.status, 206);
    assert.equal(partial.headers.get("content-type"), "video/mp4");
    assert.match(partial.headers.get("content-range"), /^bytes 0-1023\/\d+$/);
    const bytes = new Uint8Array(await partial.arrayBuffer());
    assert.equal(bytes.length, 1024);

    const invalidRange = await fetch(`${base}/assets/loading%20vid.mp4`, {
      headers: { Range: "bytes=999999999-" },
    });
    assert.equal(invalidRange.status, 416);
  } finally {
    server.closeAllConnections?.();
    await new Promise((r) => server.close(r));
  }
  count++;
  console.log(`PASS ${count}. backend serves loading vid.mp4 with video/mp4 MIME and HTTP 206 Range`);
})();

// 7. Uiverse giant-bird-69 portrait outline loader (replacing old AnalyzingImage) + CSS safeguards
check("Uiverse portrait outline loader CSS replaces old AnalyzingImage animations and CSS hides any icon on pose close button", () => {
  const aiCss = read("css/ai-integration.css");
  const v10Css = read("css/experience-v10.css");
  assert.match(aiCss, /\.px-portrait-loader\s+path\s*\{[^}]*pxPortraitDashArray\s+4s\s+ease-in-out\s+infinite[^}]*pxPortraitDashOffset\s+4s\s+linear\s+infinite[^}]*animation-duration:\s*4s\s*!important/s);
  assert.doesNotMatch(aiCss, /pxAnalyzingClip|pxAnalyzingBar|px-analyzing-image/);
  assert.match(v10Css, /\.px-pose-note-close\s+\.px-icon\s*\{\s*display:\s*none;\s*\}/);
});

check("camera pose note close button and library new-album buttons opt out of duplicate auto-icons, and approve button drops redundant checkmark", () => {
  const iconsJs = read("js/icons.js");
  assert.match(iconsJs, /btn\.dataset\.noIcon\s*===\s*"true"/);

  state.people = 2;
  state.style = "Casual";
  state.poseId = "duo-side";
  state.camera.showPoseOverlay = true;
  state.capturedPhoto = null;
  const camHtml = CameraScreen();
  assert.match(camHtml, /class="px-pose-note-close"[^>]*data-no-icon="true"/);

  state.capturedPhoto = "data:image/jpeg;base64,AA==";
  state.busy = false;
  const resHtml = renderResult();
  assert.match(resHtml, /data-action="approve"[^>]*>Lưu ảnh vào thư viện</);
  assert.doesNotMatch(resHtml, /✓\s*Lưu ảnh vào thư viện/);

  state.libraryLoading = false;
  state.albums = [];
  const libEmptyHtml = renderLibrary();
  assert.match(libEmptyHtml, /data-action="back-home"[^>]*data-no-icon="true"[^>]*>\+\s*Tạo bộ ảnh mới</);

  state.albums = [{ id: "a1", title: "Test", style: "Casual", people: 2, createdAt: Date.now(), photos: ["data:image/jpeg;base64,AA=="] }];
  const libGridHtml = renderLibrary();
  assert.match(libGridHtml, /data-action="back-home"[^>]*data-no-icon="true"[^>]*>\+\s*Bộ ảnh mới</);
  state.albums = [];
});

console.log(`ALL ${count} REGRESSION CHECKS PASSED`);
