import { state, currentPose } from "../state.js";
import { poseSVG } from "../art.js";
import { safe } from "../ui.js";
import { heading, photoGrid } from "./shared.js";
import { retakeCoaching, buildSimilarityCoaching } from "../services/pose-feedback.js";
import { PortraitOutlineLoader } from "../components/LoadingIndicators.js";

function renderReferenceMedia(pose) {
  const refImg = state.aiPreviewByPose?.[pose.id] || state.previewImage || pose.previewUrl;
  if (refImg) {
    return photoGrid([refImg], "result-photos");
  }
  return poseSVG(state.people, pose.variant ?? 0, state.background, state.style);
}

function getSimilarityBadgeText(sim) {
  if (sim.passed) return `✓ Đạt chuẩn (≥ ${sim.threshold}%)`;
  if (sim.has_person === false || sim.gate_reason === "no_person_detected") {
    return "Không thấy người trong ảnh";
  }
  if (sim.subject_count_match === false || sim.gate_reason === "subject_count_mismatch") {
    return "Sai số lượng người";
  }
  if (sim.gate_reason === "pose_below_minimum") {
    return "Chưa đạt tư thế chuẩn";
  }
  return `Nên chỉnh lại (< ${sim.threshold}%)`;
}

function renderSimilaritySection(pose) {
  const hasRef = Boolean(state.aiPreviewByPose?.[pose.id] || state.previewImage || pose.previewUrl);

  if (state.similarityLoading) {
    return `<section class="feedback-box px-similarity-box is-loading" aria-live="polite" aria-busy="true">
      <div class="px-similarity-loading-body">
        ${PortraitOutlineLoader({ className: "px-portrait-loader-similarity", label: "AI đang đối chiếu độ tương đồng ảnh" })}
        <div class="px-similarity-loading-copy">
          <div class="px-similarity-head">
            <strong class="px-similarity-loading-title"><span class="px-ai-pulse-dot" aria-hidden="true"></span>AI đang chấm điểm &amp; tạo gợi ý đặt tay chân…</strong>
            <span class="mini-badge px-ai-badge-pulse">SYSTEM-1 + VLM</span>
          </div>
          <p>Đang đối chiếu ảnh chụp với ảnh mẫu để chấm điểm và đề xuất cách tạo dáng.</p>
        </div>
      </div>
      <div class="px-ai-shimmer-track" aria-hidden="true"><span></span></div>
    </section>`;
  }

  if (state.similarityResult) {
    const sim = state.similarityResult;
    const b = sim.breakdown || {};
    const coaching = buildSimilarityCoaching(sim);
    const metrics = [
      ["Tư thế & tay chân", b.pose_alignment ?? 0],
      ["Góc máy & bố cục", b.framing_and_angle ?? 0],
      ["Bối cảnh & ánh sáng", b.scene_and_background ?? 0],
      ["Tương đồng tổng thể", b.overall_visual_match ?? 0],
    ];
    return `<section class="feedback-box px-similarity-box ${sim.passed ? "is-passed" : "is-retake"}" aria-live="polite">
      <div class="px-similarity-head">
        <div>
          <span class="px-eyebrow">ĐÁNH GIÁ ĐỘ KHỚP AI (STAGE 3)</span>
          <h3>Điểm tương đồng: <strong>${safe(sim.similarity_score)}%</strong></h3>
        </div>
        <span class="px-similarity-badge ${sim.passed ? "is-pass" : "is-warn"}">${safe(getSimilarityBadgeText(sim))}</span>
      </div>
      <div class="px-similarity-meters" hidden aria-hidden="true">
        ${metrics
          .map(
            ([label, val]) => `<div class="px-meter-row">
              <div class="px-meter-label"><span>${safe(label)}</span><strong>${safe(val)}%</strong></div>
              <div class="px-meter-track"><span style="width:${Math.max(0, Math.min(100, Number(val) || 0))}%"></span></div>
            </div>`,
          )
          .join("")}
      </div>
      <div class="px-similarity-coaching">
        <strong>${safe(coaching.title)}</strong>
        <ul>${coaching.tips.map((t) => `<li>${safe(t)}</li>`).join("")}</ul>
      </div>
      <div class="px-similarity-actions">
        <button type="button" class="btn btn-outline" data-action="evaluate-similarity">Chấm điểm lại bằng AI</button>
      </div>
    </section>`;
  }

  const fallback = retakeCoaching();
  return `<section class="feedback-box">
    <div class="px-similarity-head">
      <strong>${safe(fallback.title)}</strong>
      ${hasRef ? `<button type="button" class="btn btn-outline" data-action="evaluate-similarity">Chấm điểm khớp bằng AI</button>` : ""}
    </div>
    ${state.similarityError ? `<p class="px-similarity-note">${safe(state.similarityError)}</p>` : ""}
    <ul>${fallback.tips.map((t) => `<li>${safe(t)}</li>`).join("")}</ul>
  </section>`;
}

/** Result screen retains side-by-side photo vs template for final approval. */
export function renderResult() {
  const pose = currentPose();
  if (!pose || !state.capturedPhoto)
    return `${heading("RESULT", "Chưa có ảnh", "Quay lại camera để chụp.")}<button class="btn btn-soft" data-action="go-camera">Quay lại camera</button>`;
  const hasAiComposite = Boolean(state.aiPreviewByPose?.[pose.id] || state.previewImage);
  return `${heading("RESULT & APPROVAL", "Kiểm tra kết quả ♡", "Đối chiếu ảnh nhóm với pose đã chọn trước khi lưu.")}
 <div class="ux-result-tabs" role="group" aria-label="Chọn ảnh để xem trên điện thoại">
 <button type="button" class="${state.resultTab === "mine" ? "active" : ""}" data-action="set-result-tab" data-tab="mine" aria-pressed="${state.resultTab === "mine"}">Ảnh của bạn</button>
 <button type="button" class="${state.resultTab === "sample" ? "active" : ""}" data-action="set-result-tab" data-tab="sample" aria-pressed="${state.resultTab === "sample"}">${hasAiComposite ? "Ảnh ghép AI mẫu" : "Pose mẫu"}</button>
 </div>
 <div class="result-grid ux-result-grid ux-result-${state.resultTab}"><section class="content-card result-preview"><div class="section-heading"><h2>Ảnh của bạn</h2><span class="pill-status">Đã sẵn sàng</span></div>${photoGrid([state.capturedPhoto], "result-photos")}<div class="comparison-caption", hidden = "true"><strong>YOUR MOMENT</strong><small>${state.people} người</small></div></section>
 <section class="content-card result-reference"><div class="section-heading"><h2>${hasAiComposite ? "Ảnh ghép AI tham chiếu" : "Ảnh mẫu đã chọn"}</h2><span class="mini-badge">${hasAiComposite ? "AI PREVIEW" : "REFERENCE"}</span></div>${renderReferenceMedia(pose)}<div class="comparison-caption", hidden = "true"><strong>${safe(pose.title)}</strong><small>${safe(state.style)}</small></div></section></div>
 ${renderSimilaritySection(pose)}
 <!-- Naming is required before approval; the album title is saved with the photo. -->
 <section class="px-photo-naming" aria-labelledby="photoNamingHeading">
   <div class="px-photo-naming-head"><div><span class="px-photo-naming-eyebrow">LƯU KHOẢNH KHẮC</span><h2 id="photoNamingHeading">Đặt tên cho bức ảnh</h2></div><span class="px-photo-naming-step">01 / 01</span></div>
   <label for="photoTitle">Tên ảnh <span aria-hidden="true">*</span></label>
   <input id="photoTitle" type="text" maxlength="60" value="${safe(state.photoTitle)}" placeholder="Ví dụ: Ngày vui cùng hội bạn" autocomplete="off" aria-describedby="photoTitleHelp photoTitleError" required />
   <p id="photoTitleHelp" class="px-photo-naming-help">Tên sẽ xuất hiện trong Thư viện và khi bạn tải ảnh về.</p>
   <p id="photoTitleError" class="px-photo-naming-error" role="alert" hidden></p>
 </section>
 <div class="approval-bar"><div><strong>Hài lòng với bức ảnh?</strong><p>Đặt tên và lưu ảnh vào thư viện trên thiết bị hiện tại.</p></div><div class="approval-actions"><button class="btn btn-outline" data-action="retake" type="button" ${state.busy ? "disabled" : ""}>Chụp lại</button><button class="btn btn-primary" data-action="approve" type="button" ${state.busy ? "disabled" : ""}>${state.busy ? "Đang lưu…" : "Lưu ảnh vào thư viện"}</button></div></div>`;
}
