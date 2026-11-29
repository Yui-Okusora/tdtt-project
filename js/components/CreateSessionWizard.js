/** 3-stage guided session creation. Inputs and selected config remain in state.js. */
import { state, inputsReady } from "../state.js";
import { guidePhoto } from "../data/quick-guide.js";
import { safe } from "../ui.js";
import { iconMarkup } from "../icons.js";
import { BaseCard, PrimaryButton, TextButton } from "./primitives.js";
import { evaluateDemoPhoto } from "../services/input-photo-demo.js";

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
 <img src="assets/guide/${name.toLowerCase()}-${state.people}.webp" alt="Ví dụ tạo dáng ${name} cho ${state.people} người" loading="lazy"/>
 <span class="px-style-caption"><strong>${name}</strong><small>${caption}</small>${state.style === name ? iconMarkup("checkbox") : ""}</span></button>`,
   )
   .join("")}</div>
 <div class="px-stage-footer">${TextButton({ label: "Quay lại", action: "wizard-back" })}${PrimaryButton({ label: "Chuẩn bị ảnh", action: "wizard-next" })}</div>`,
  });
}
/** Demo verdict is read from the selected script, never from pixel recognition. */
function uploadTile(kind, label, hint, img) {
  const result = evaluateDemoPhoto(
    kind,
    state.inputDemoScenario,
    Boolean(img),
    state.people,
    state.inputFileValidated[kind],
  );
  const display = result.status !== "empty";
  const icon = ["valid", "technical"].includes(result.status)
    ? "checkbox"
    : ["invalid", "unchecked"].includes(result.status)
      ? "camera-off"
      : "cloud-upload";
  return `<section class="px-upload-tile px-demo-tile px-demo-${result.status}" aria-label="${safe(label)}">
    <div class="px-upload-art px-demo-photo-art">
      ${img ? `<img src="${img}" alt="Ảnh vừa tải lên: ${safe(label)}"/>` : `${iconMarkup("cloud-upload")}<span>JPG · PNG · WebP · ảnh thiết bị hỗ trợ</span>`}
      ${display ? `<span class="px-demo-image-tag px-demo-image-tag-${result.status}">${iconMarkup(icon)} ${safe(result.title)}</span>` : ""}
    </div>
    <div class="px-upload-content"><div><strong>${safe(label)}</strong><p>${img ? "Đã tải ảnh · Có thể thay ảnh" : safe(hint)}</p></div></div>
    <div class="px-upload-buttons">
      <button type="button" data-action="upload-input" data-kind="${kind}">${iconMarkup("cloud-upload")}${img ? "Thay ảnh" : "Tải ảnh"}</button>
      <button type="button" data-action="camera-input" data-kind="${kind}">${iconMarkup("camera")}Chụp ảnh</button>
    </div>
    <div class="px-demo-result px-demo-result-${result.status}" role="status" aria-live="polite">
      <div class="px-demo-result-heading">${iconMarkup(icon)}<strong>${safe(result.title)}</strong>${display ? `<span class="px-demo-label">${state.inputDemoScenario === "technical" ? "" : ""}</span>` : ""}</div>
      <p>${safe(result.detail)}</p>
      ${result.instruction ? `<p class="px-demo-fix">${safe(result.instruction)}</p>` : ""}
    </div>
  </section>`;
}

function renderAiValidationError() {
  const err = state.aiValidationError;
  if (!err) return "";
  const v = err.validation || {};
  const issues = [];
  if (v.bg_valid?.choice === "no" || (typeof v.bg_usability?.score === "number" && v.bg_usability.score < 1.0)) {
    issues.push("Ảnh background chưa đạt chuẩn không gian/ánh sáng để ghép chủ thể (hãy chọn ảnh nền rõ, có khoảng trống đứng hoặc ngồi).");
  }
  if (v.subj_valid?.choice === "no" || (typeof v.subject_usability?.score === "number" && v.subject_usability.score < 1.0)) {
    issues.push("Ảnh chủ thể/nhóm chưa rõ mặt hoặc trang phục (hãy chọn ảnh chụp rõ người, ít bị che khuất).");
  }
  if (!issues.length) {
    issues.push(err.message || "Ảnh đầu vào chưa đạt bộ lọc chất lượng System-1 AI. Hãy thay ảnh rõ nét hơn.");
  }
  return `<div class="px-ai-validation-alert" role="alert">
    <strong>${iconMarkup("camera-off")} Kiểm tra chất lượng AI (System-1) chưa đạt</strong>
    <ul>${issues.map((item) => `<li>${safe(item)}</li>`).join("")}</ul>
  </div>`;
}

function uploadStep() {
  const ready = inputsReady();
  const bgResult = evaluateDemoPhoto(
    "background",
    state.inputDemoScenario,
    !!state.backgroundPhoto,
    state.people,
    state.inputFileValidated.background,
  );
  const groupResult = evaluateDemoPhoto(
    "group",
    state.inputDemoScenario,
    !!state.groupPhoto,
    state.people,
    state.inputFileValidated.group,
  );
  const invalid = [bgResult, groupResult].filter((result) =>
    ["invalid", "unchecked"].includes(result.status),
  );
  const missing = [bgResult, groupResult].filter(
    (result) => result.status === "empty",
  );
  const message = ready
    ? state.inputDemoScenario === "technical"
      ? "Hai tệp đã qua kiểm tra kỹ thuật; chưa xác thực nội dung ảnh."
      : "Cả hai ảnh đang ở trạng thái hợp lệ."
    : missing.length
      ? `Cần tải đủ 2 ảnh. Hiện còn thiếu ${missing.length} ảnh.`
      : state.inputDemoScenario === "technical"
        ? "Cần tải lại ảnh đã chọn trong chế độ demo để kiểm tra kỹ thuật."
        : `Có ${invalid.length} ảnh không hợp lệ. Hãy xem hướng dẫn sửa bên dưới từng ảnh.`;
  return BaseCard({
    eyebrow: "03 / ẢNH ĐẦU VÀO",
    title: "Kiểm tra ảnh trước khi chọn pose",
    body: `
      <p class="px-stage-hint">Background cần không có người; ảnh nhóm cần đầy đủ toàn thân và đúng số người.</p>
      <div class="px-upload-grid">${uploadTile("background", "Ảnh background", "Ảnh phông nền, không có người", state.backgroundPhoto)}
        ${uploadTile("group", "Ảnh của nhóm", `Ảnh toàn thân đủ ${state.people} người`, state.groupPhoto)}</div>
      <div class="px-demo-summary ${ready ? "is-valid" : ""}" role="status" aria-live="polite">${iconMarkup(ready ? "checkbox" : "sparkles")}<span>${safe(message)}</span></div>
      ${renderAiValidationError()}
      <div class="px-upload-note"><span>${state.inputDemoScenario === "technical" ? "Chế độ thường: JPG/PNG/WebP/AVIF, tối đa 10 MB, cạnh ngắn tối thiểu 480px. Nội dung ảnh chưa được AI xác thực." : ""}</span></div>
      <div class="px-stage-footer">${TextButton({ label: "Quay lại", action: "wizard-back" })}${PrimaryButton({ label: state.analyzing ? "AI đang phân tích…" : "Gợi ý tư thế", action: "request-suggestions", icon: "sparkles", disabled: !ready || state.analyzing })}</div>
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
