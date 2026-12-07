/** Swipe-enabled pose explorer. Browser scrolling supplies native touch momentum. */
import {
  state,
  poseList,
  inputsReady,
  INITIAL_VISIBLE_POSES,
  LOAD_MORE_POSE_STEP,
  MAX_POSE_LOAD_MORE_CLICKS,
} from "../state.js";
import { poseSVG } from "../art.js";
import { iconMarkup } from "../icons.js";
import { safe } from "../ui.js";
import { PrimaryButton } from "./primitives.js";
import { LoadingVideo } from "./LoadingIndicators.js";

function renderPoseMedia(pose, index) {
  if (pose.previewUrl) {
    return `<img class="pose-illustration px-pose-real-img" src="${safe(pose.previewUrl)}" alt="${safe(pose.title)}" loading="lazy" />`;
  }
  return poseSVG(state.people, pose.variant ?? index, state.background, state.style);
}

function renderSkeletonStage() {
  const skeletonCards = Array.from({ length: 6 }, (_, i) => `
    <article class="px-carousel-card is-skeleton" aria-hidden="true">
      <div class="px-pose-photo px-skeleton-box"></div>
      <div class="px-pose-footer">
        <span class="px-skeleton-pill px-skeleton-box"></span>
        <span class="px-skeleton-btn px-skeleton-box"></span>
      </div>
    </article>`).join("");

  return `<div class="px-pose-loading-stage" aria-busy="true">
    <div class="px-carousel-row" aria-hidden="true">
      <button type="button" class="px-carousel-arrow" disabled aria-label="Pose trước">${iconMarkup("arrow-badge-left")}</button>
      <div class="px-pose-track is-skeleton-track">${skeletonCards}</div>
      <button type="button" class="px-carousel-arrow" disabled aria-label="Pose sau">${iconMarkup("arrow-badge-right")}</button>
    </div>
    <div class="px-ai-loading-overlay" role="status" aria-live="polite">
      <div class="px-ai-loading-card">
        ${LoadingVideo({ className: "px-loading-video-pose", label: "Đang phân tích bối cảnh và tìm tư thế" })}
        <strong class="px-thinking-title"><span>AI đang phân tích bối cảnh &amp; tìm tư thế phù hợp</span><span class="px-thinking-dots" aria-hidden="true"><span></span><span></span><span></span></span></strong>
        <p id="poseThinkingText" class="px-thinking-status">Đang đọc bố cục &amp; ánh sáng ảnh nền…</p>
        <button type="button" class="btn btn-outline px-ai-cancel-btn" data-action="cancel-suggestions">Hủy &amp; quay lại tải ảnh</button>
      </div>
    </div>
  </div>`;
}

export function PoseCarousel() {
  if (!inputsReady() || (!state.recommendationsReady && !state.analyzing)) {
    return `<section class="px-pose-empty"><div class="px-empty-symbol">${iconMarkup("sparkles")}</div><p class="px-kicker">KHO POSE</p><h1>Ý tưởng đang chờ bạn.</h1><p>Hoàn thành ba bước tạo buổi chụp để xem tư thế phù hợp với nhóm.</p>${PrimaryButton({ label: "Tạo buổi chụp", action: "start-wizard" })}</section>`;
  }
  if (state.analyzing) {
    return `<section class="px-pose-page"><div class="px-pose-heading"><div><p class="px-kicker">AI POSE DISCOVERY</p><h1>Đang tìm tư thế.<br><em>Vui lòng đợi giây lát.</em></h1><p>${state.people} người · ${safe(state.style)} · Đang phân tích ảnh đầu vào</p></div><button class="px-icon-button px-reset-session" type="button" data-action="cancel-suggestions" aria-label="Hủy và quay lại tải ảnh">${iconMarkup("arrow-badge-left")}</button></div>
 ${renderSkeletonStage()}</section>`;
  }
  const allPoses = poseList();
  const clicks = Math.min(
    MAX_POSE_LOAD_MORE_CLICKS,
    Math.max(0, Number(state.poseLoadMoreClicks) || 0),
  );
  const visibleLimit = INITIAL_VISIBLE_POSES + clicks * LOAD_MORE_POSE_STEP;
  const shown = allPoses.slice(0, visibleLimit);
  const remainingClicks = MAX_POSE_LOAD_MORE_CLICKS - clicks;
  const remainingPoses = Math.max(0, allPoses.length - shown.length);
  const canLoadMore = remainingClicks > 0 && remainingPoses > 0;
  const nextBatch = Math.min(LOAD_MORE_POSE_STEP, remainingPoses);
  const totalPages = Math.max(1, Math.ceil(shown.length / 3));
  state.poseIndex = Math.min(
    Math.max(0, state.poseIndex || 0),
    Math.max(0, shown.length - 1),
  );
  const aiHint = state.aiAnalysis?.placement_hint
    ? `<p class="px-ai-scene-hint">${iconMarkup("sparkles")} <strong>Gợi ý bối cảnh AI:</strong> ${safe(state.aiAnalysis.placement_hint)}</p>`
    : "";

  return `<section class="px-pose-page"><div class="px-pose-heading"><div><p class="px-kicker">${state.aiCandidates.length ? "AI POSE DISCOVERY" : "POSE DISCOVERY"}</p><h1>Chọn một tư thế.<br><em>Để khoảnh khắc lên tiếng.</em></h1><p>${state.people} người · ${safe(state.style)} · Vuốt ngang để khám phá</p>${aiHint}</div><button class="px-icon-button px-reset-session" type="button" data-action="start-wizard" aria-label="Thay đổi cấu hình">${iconMarkup("arrow-badge-left")}</button></div>
 <div class="px-carousel-row"><button type="button" class="px-carousel-arrow" data-action="carousel-prev" aria-label="Pose trước">${iconMarkup("arrow-badge-left")}</button>
 <div class="px-pose-track" id="poseCarouselTrack" tabindex="0" aria-label="Danh sách mẫu pose, có thể cuộn ngang">${shown
   .map(
     (pose, i) => `<article class="px-carousel-card ${i === state.poseIndex ? "is-featured" : ""}" data-pose-index="${i}">
  <button type="button" class="px-pose-photo" data-action="open-pose-detail" data-id="${safe(pose.id)}" aria-label="Mở xem lớn mẫu ${safe(pose.title)}">${renderPoseMedia(pose, i)}</button>
  <div class="px-pose-footer"><span>POSE ${String(i + 1).padStart(2, "0")}</span><button type="button" class="px-outline-button" data-action="open-pose-detail" data-id="${safe(pose.id)}">Xem tư thế ${iconMarkup("arrow-badge-right")}</button></div></article>`,
   )
   .join("")}</div>
 <button type="button" class="px-carousel-arrow" data-action="carousel-next" aria-label="Pose sau">${iconMarkup("arrow-badge-right")}</button></div>
 <div class="px-carousel-bottom"><div class="px-carousel-dots px-dots-desktop" aria-label="${totalPages} trang tư thế">${Array.from({ length: totalPages }, (_, i) => i * 3).map((start, i) => `<button type="button" class="${Math.floor(state.poseIndex / 3) === i ? "is-active" : ""}" data-action="carousel-to" data-index="${start}" aria-label="Trang ${i + 1} / ${totalPages}"></button>`).join("")}</div>
 <div class="px-carousel-dots px-dots-mobile" aria-label="${shown.length} mẫu tư thế">${shown.map((_, i) => `<button type="button" class="${i === state.poseIndex ? "is-active" : ""}" data-action="carousel-to" data-index="${i}" aria-label="Tư thế ${i + 1} / ${shown.length}"></button>`).join("")}</div>
 <small class="px-carousel-page-number" id="posePageNumber">Trang ${Math.floor(state.poseIndex / 3) + 1} / ${totalPages}</small>${
   canLoadMore
     ? `<button type="button" class="btn btn-outline px-load-more-poses" data-action="load-more-poses">Xem thêm ${nextBatch} pose (còn ${remainingClicks} lượt)</button>`
     : ""
 }</div></section>`;
}
