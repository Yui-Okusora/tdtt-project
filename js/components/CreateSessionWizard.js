/** 3-stage guided session creation. Inputs and selected config remain in state.js. */
import { state, inputsReady } from "../state.js";
import { guidePhoto } from "../data/quick-guide.js";
import { safe } from "../ui.js";
import { iconMarkup } from "../icons.js";
import { BaseCard, PrimaryButton, TextButton } from "./primitives.js";
import { evaluateUploadPhoto } from "../services/input-photo-validation.js";
import { PortraitOutlineLoader } from "./LoadingIndicators.js";

function stageProgress() {
  const labels = ["Số người", "Phong cách", "Ảnh đầu vào"];
  return `<div class="px-wizard-progress" role="group" aria-label="Tiến trình tạo buổi chụp">${labels.map((name, i) => `<div class="px-wizard-step ${i + 1 < state.wizardStep ? "is-done" : ""} ${i + 1 === state.wizardStep ? "is-current" : ""}" ${i + 1 === state.wizardStep ? 'aria-current="step"' : ""}><span>${i + 1 < state.wizardStep ? iconMarkup("checkbox") : i + 1}</span><small>${name}</small></div>`).join("")}</div>`;
}
function peopleStep() {
  return BaseCard({
    eyebrow: "01 / SỐ NGƯỜI",
    title: "Ai sẽ xuất hiện trong khung hình?",
    body: `
 <p class="px-stage-hint">Chọn số lượng người tham gia để gợi ý tư thế chính xác hơn.</p>
 <div class="px-people-choices" role="group" aria-label="Số người tham gia">${[1, 2, 3, 4].map((n) => `<button data-action="set-count" data-count="${n}" aria-pressed="${state.people === n}" type="button" class="px-people-choice ${state.people === n ? "is-selected" : ""}">${iconMarkup("users")}<strong>${n}</strong><span>người</span></button>`).join("")}</div>
 <div class="px-stage-footer">${PrimaryButton({ label: "Chọn phong cách", action: "wizard-next" })}</div>`,
  });
}
function styleStep() {
  const styles = [
    ["Casual", ""],
    ["Fashion", ""],
    ["JoJo", ""],
    ["Sporty", ""],
    ["Funny", ""],
    ["Cool", ""],
  ];
  return BaseCard({
    eyebrow: "02 / PHONG CÁCH",
    title: "Bạn muốn bộ ảnh mang cảm giác nào?",
    body: `
 <p class="px-stage-hint">Chạm vào hình minh họa phù hợp với cá tính của nhóm.</p>
 <div class="px-visual-style-grid">${styles
   .map(
     ([
       name,
       caption,
     ]) => `<button type="button" class="px-visual-style ${state.style === name ? "is-selected" : ""}" data-action="set-style" data-style="${name}" aria-pressed="${state.style === name}" aria-label="Chọn phong cách ${name}">
 <img src="${guidePhoto(name, state.people)}" alt="Ví dụ tạo dáng ${name} cho ${state.people} người" loading="lazy"/>
 <span class="px-style-caption"><strong>${name}</strong><small>${caption}</small>${state.style === name ? iconMarkup("checkbox") : ""}</span></button>`,
   )
   .join("")}</div>
 <div class="px-stage-footer">${TextButton({ label: "Quay lại", action: "wizard-back" })}${PrimaryButton({ label: "Chuẩn bị ảnh", action: "wizard-next" })}</div>`,
  });
}
/** Demo verdict is read from the selected script, never from pixel recognition. */
function uploadTile(kind, label, hint, img) {
  const result = evaluateUploadPhoto(kind, Boolean(img), state.aiValidation[kind], state.isUploading[kind], state.people);
  const display = result.status !== "empty";
  const icon = result.status === "loading"
    ? "sparkles"
    : ["valid", "technical"].includes(result.status)
      ? "checkbox"
    : ["invalid", "unchecked"].includes(result.status)
      ? "camera-off"
      : "cloud-upload";
  const isLoading = result.status === "loading";
  const tagIcon = isLoading
    ? `<span class="px-ai-pulse-dot" aria-hidden="true"></span>`
    : iconMarkup(icon);
  return `<section class="px-upload-tile px-demo-tile px-demo-${result.status} ${state.isUploading[kind] ? "is-loading" : ""}" aria-label="${safe(label)}">
    <div class="px-upload-art px-demo-photo-art">
      ${img ? `<img src="${img}" alt="Ảnh vừa tải lên: ${safe(label)}"/>` : `${iconMarkup("cloud-upload")}<span>JPG · PNG · WebP · ảnh thiết bị hỗ trợ</span>`}
      ${isLoading ? `<div class="px-upload-analyzing-overlay"><div class="px-upload-analyzing-badge">${PortraitOutlineLoader({ className: "px-portrait-loader-upload", label: `AI đang phân tích ${label}` })}</div></div>` : ""}
      ${display ? `<span class="px-demo-image-tag px-demo-image-tag-${result.status}">${tagIcon} ${safe(result.title)}</span>` : ""}
    </div>
    <div class="px-upload-content"><div><strong>${safe(label)}</strong><p>${img ? "Đã tải ảnh · Có thể thay ảnh" : safe(hint)}</p></div></div>
    <div class="px-upload-buttons">
      <button type="button" data-action="upload-input" data-kind="${kind}">${iconMarkup("cloud-upload")}${img ? "Thay ảnh" : "Tải ảnh"}</button>
      <button type="button" data-action="camera-input" data-kind="${kind}">${iconMarkup("camera")}Chụp ảnh</button>
      ${state.aiValidation[kind]?.serviceError ? `<button type="button" data-action="retry-input-validation" data-kind="${kind}">${iconMarkup("refresh-cw")}Thử kiểm tra lại</button>` : ""}
    </div>
    <div class="px-demo-result px-demo-result-${result.status}" role="status" aria-live="polite" ${isLoading ? 'aria-busy="true"' : ""}>
      <div class="px-demo-result-heading">${tagIcon}<strong>${safe(result.title)}</strong>${isLoading ? `<span class="mini-badge px-ai-badge-pulse">SYSTEM-1</span>` : ""}</div>
      <p>${safe(result.detail)}</p>
      ${result.instruction ? `<p class="px-demo-fix">${safe(result.instruction)}</p>` : ""}
      ${isLoading ? `<div class="px-ai-shimmer-track" aria-hidden="true"><span></span></div>` : ""}
    </div>
  </section>`;
}


function uploadStep() {
  const ready = inputsReady();
  const bgResult = evaluateUploadPhoto("background", !!state.backgroundPhoto, state.aiValidation.background, state.isUploading.background, state.people);
  const groupResult = evaluateUploadPhoto("group", !!state.groupPhoto, state.aiValidation.group, state.isUploading.group, state.people);
  const results = [bgResult, groupResult];
  const missing = results.filter((r) => r.status === "empty").length;
  const loading = results.some((r) => r.status === "loading");
  const message = ready
    ? "Cả hai ảnh đã được AI xác nhận. Có thể gợi ý tư thế."
    : missing ? `Còn thiếu ${missing} ảnh.`
    : loading ? "AI đang kiểm tra ảnh đầu vào…"
    : "Ảnh chưa đạt kiểm tra AI. Xem hướng dẫn bên dưới từng ảnh.";
  return BaseCard({
    eyebrow: "03 / ẢNH ĐẦU VÀO",
    title: "Kiểm tra ảnh trước khi chọn pose",
    body: `
      <p class="px-stage-hint">Background cần không có người; ảnh nhóm cần đầy đủ toàn thân và đúng số người.</p>
      <div class="px-upload-grid">${uploadTile("background", "Ảnh background", "Ảnh phông nền, không có người", state.backgroundPhoto)}
        ${uploadTile("group", "Ảnh của nhóm", `Ảnh toàn thân đủ ${state.people} người`, state.groupPhoto)}</div>
      <div class="px-demo-summary ${ready ? "is-valid" : loading ? "is-loading" : ""}" role="status" aria-live="polite" ${loading ? 'aria-busy="true"' : ""}>${loading ? `<span class="px-ai-pulse-dot" aria-hidden="true"></span>` : iconMarkup(ready ? "checkbox" : "sparkles")}<span>${safe(message)}</span></div>
      
      <div class="px-upload-note"><span>JPG/PNG/WebP/AVIF · tối đa 10 MB · cạnh ngắn tối thiểu 480px. Kết quả nội dung do AI đánh giá, không phải mô phỏng.</span></div>
      <div class="px-stage-footer">${TextButton({ label: "Quay lại", action: "wizard-back" })}${PrimaryButton({ label: state.analyzing ? "AI đang phân tích…" : "Gợi ý tư thế", action: "request-suggestions", icon: "sparkles", disabled: !ready || state.analyzing || state.isUploading.background || state.isUploading.group })}</div>
    `,
  });
}

export function CreateSessionWizard() {
  const stage =
    [peopleStep, styleStep, uploadStep][state.wizardStep - 1] || peopleStep;
  return `<div class="px-home-page">
  ${state.wizardStep === 1 ? `<div class="px-home-hero"><div><p class="px-kicker">Chụp ngay không bay 5tr</p><h1>Pose bá đạo điểm nhấn tự tạo<br><em>Pose duyên dáng đáng bỏ công</em></h1></div></div>` : ""}
  <div class="px-wizard-shell"><div class="px-wizard-top"><div><span class="px-eyebrow">TẠO BUỔI CHỤP MỚI</span><h2>Mình bắt đầu nhé?</h2></div><span class="px-step-count">Bước ${state.wizardStep} / 3</span></div>
  ${stageProgress()}${stage()}</div>
 </div>`;
}
