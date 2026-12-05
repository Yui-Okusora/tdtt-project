/** Regression checks for the 5 UI/UX bug fixes. */
import assert from "node:assert/strict";
import fs from "node:fs";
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
const { renderResult } = await import("../js/views/result.js");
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

// 1. Appearance modal flex scroll layout (no content bleeding under Close bar)
check("appearance modal uses dedicated scroll container and fixed footer", () => {
  const appJs = read("js/app.js");
  const v12Css = read("css/v12-integration.css");
  assert.match(appJs, /class="px-appearance-scroll"/);
  assert.match(v12Css, /\.modal\.appearance-modal\s*\{[^}]*display:\s*flex;[^}]*flex-direction:\s*column;[^}]*overflow:\s*hidden;[^}]*padding:\s*0;/s);
  assert.match(v12Css, /\.appearance-modal \.px-appearance-scroll\s*\{[^}]*flex:\s*1;[^}]*overflow-y:\s*auto;/s);
  assert.match(v12Css, /\.appearance-modal \.modal-actionbar\s*\{[^}]*flex:\s*none;/s);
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
  assert.match(html, /data-action="cancel-suggestions"/);
  assert.doesNotMatch(html, /pose-svg/);

  state.analyzing = false;
});

// 3. Similarity loading box has pulse/shimmer visual indicators
check("result similarity loading box includes pulse dot, badge pulse, and shimmer track", () => {
  state.poseId = "duo-side";
  state.capturedPhoto = "data:image/jpeg;base64,AA==";
  state.similarityLoading = true;
  state.similarityResult = null;

  const html = renderResult();
  assert.match(html, /px-similarity-box is-loading/);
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

console.log(`ALL ${count} REGRESSION CHECKS PASSED`);
