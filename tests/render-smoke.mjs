/** Fast component-level smoke checks. Run: node tests/render-smoke.mjs */
import assert from "node:assert/strict";
import { state } from "../js/state.js";
import { MainLayout } from "../js/components/MainLayout.js";
import { CreateSessionWizard } from "../js/components/CreateSessionWizard.js";
import { PoseCarousel } from "../js/components/PoseCarousel.js";
import { PoseDetailModal } from "../js/components/PoseDetailModal.js";
import { CameraScreen } from "../js/components/CameraScreen.js";
const checks = [];
function test(label, ok) {
  assert.ok(ok, label);
  checks.push(label);
}
test(
  "3 bottom-nav tabs",
  (MainLayout().match(/class="px-tab/g) || []).length === 3,
);
test(
  "wizard: 4 person options without hero banner",
  (CreateSessionWizard().match(/data-action="set-count"/g) || []).length === 4 &&
    !CreateSessionWizard().includes("px-home-hero"),
);
state.wizardStep = 2;
test(
  "wizard: 6 text-only visual styles",
  (CreateSessionWizard().match(/data-action="set-style"/g) || []).length === 6 &&
    !CreateSessionWizard().includes("<img "),
);
state.wizardStep = 3;
test(
  "wizard: 2 image inputs",
  (CreateSessionWizard().match(/data-action="upload-input"/g) || []).length ===
    2,
);
test(
  "wizard: missing photos disable CTA",
  /data-action="request-suggestions"[^>]+disabled/.test(CreateSessionWizard()),
);
state.backgroundPhoto = "data:image/png;base64,Zw==";
state.groupPhoto = "data:image/png;base64,Zw==";
test(
  "wizard: photo uploads alone do not bypass AI validation",
  /data-action="request-suggestions"[^>]+disabled/.test(CreateSessionWizard()),
);
state.aiValidation.background = { valid: true };
state.aiValidation.group = { valid: true, validatedPeopleCount: state.people };
test(
  "wizard: two valid AI verdicts enable CTA",
  !/data-action="request-suggestions"[^>]+disabled/.test(CreateSessionWizard()),
);
state.recommendationsReady = true;
test(
  "pose: six suggestions by default",
  (PoseCarousel().match(/class="px-carousel-card/g) || []).length === 6,
);
test(
  "pose: exactly two desktop pages",
  (
    PoseCarousel().match(/data-action="carousel-to" data-index="(?:0|3)"/g) ||
    []
  ).length >= 2,
);
test(
  "pose: six mobile dots",
  (PoseCarousel().match(/aria-label="Tư thế [1-6] \/ 6"/g) || []).length === 6,
);
test(
  "pose: full-screen modal sticky CTA without title, prompt, or preview button",
  PoseDetailModal("duo-side").includes("px-detail-sticky") &&
    !PoseDetailModal("duo-side").includes("<h2>") &&
    !PoseDetailModal("duo-side").includes("px-detail-tip") &&
    !PoseDetailModal("duo-side").includes('data-action="preview-pose"'),
);
state.poseId = "duo-side";
state.camera.stream = {};
test(
  "camera: removed timer, grid, opacity slider, zoom slider, and upload button",
  !CameraScreen().includes('data-action="set-timer"') &&
    !CameraScreen().includes('data-action="toggle-grid"') &&
    !CameraScreen().includes('id="poseOpacity"') &&
    !CameraScreen().includes('id="zoomCamera"') &&
    !CameraScreen().includes('data-action="open-file"'),
);
test(
  "camera: small pose reference card",
  CameraScreen().includes("px-pose-note-image") &&
    !CameraScreen().includes("px-guide-svg"),
);
test(
  "camera: capture, camera-rotate flip, pose toggle in bottom bar, static skeleton canvas, and status badge (no corner ref or skeleton toggle)",
  (() => {
    const camHtml = CameraScreen();
    const bottomIdx = camHtml.indexOf('class="px-camera-bottom"');
    const bottomHtml = bottomIdx !== -1 ? camHtml.slice(bottomIdx) : "";
    return (
      ["capture-photo", "flip-camera", "toggle-pose-overlay"].every((a) =>
        bottomHtml.includes(`data-action="${a}"`),
      ) &&
      !camHtml.includes('data-action="toggle-realtime-pose"') &&
      !camHtml.includes('class="px-camera-tools"') &&
      !camHtml.includes('id="refSkeletonCanvas"') &&
      camHtml.includes('data-tabler-name="camera-rotate"') &&
      camHtml.includes('id="poseSkeletonCanvas"') &&
      camHtml.includes('id="skeletonStatusBadge"')
    );
  })(),
);
state.camera.skeletonPreparing = true;
test(
  "camera: skeletonPreparing renders loading video screen with cancel button",
  CameraScreen().includes("px-camera-preparing") &&
    CameraScreen().includes('id="skeletonThinkingText"') &&
    CameraScreen().includes('data-action="cancel-skeleton-prepare"') &&
    CameraScreen().includes("px-loading-video"),
);
state.camera.skeletonPreparing = false;
console.log(`PASS: ${checks.length} component checks`);
