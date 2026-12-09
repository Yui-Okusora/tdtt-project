/** Focused camera screen. Stream is attached by app.js after every render. */
import { state, currentPose } from "../state.js";
import { iconMarkup } from "../icons.js";
import { safe } from "../ui.js";
import { poseSVG } from "../art.js";
import { LoadingVideo } from "./LoadingIndicators.js";

const cameraButton = (action, icon, label, extra = "") =>
  `<button type="button" class="px-camera-control" data-action="${action}" aria-label="${safe(label)}" title="${safe(label)}" ${extra}>${iconMarkup(icon)}<span>${safe(label)}</span></button>`;

function renderCornerPoseReference(pose) {
  const refImg = state.aiPreviewByPose?.[pose.id] || state.previewImage || pose.previewUrl;
  if (refImg) {
    return `<img class="pose-illustration px-pose-real-img" src="${safe(refImg)}" alt="Ảnh preview tư thế đang chọn" />`;
  }
  return poseSVG(state.people, pose.variant ?? 0, state.background, state.style);
}

export function CameraScreen() {
  const pose = currentPose();
  if (!pose)
    return `<div class="px-no-camera"><p>Vui lòng chọn tư thế trước khi mở camera.</p><button type="button" data-action="back-poses">Quay lại kho pose</button></div>`;
  const live = Boolean(state.camera.stream),
    photo = state.capturedPhoto;
  const camera = state.camera;
  const hasAiComposite = Boolean(state.aiPreviewByPose?.[pose.id]);

  if (camera.skeletonPreparing) {
    return `<section class="px-camera-screen px-camera-preparing" id="pxCameraScreen" aria-label="Đang chuẩn bị khung xương mẫu">
      <div class="px-pose-loading-stage px-camera-preparing-stage" aria-busy="true">
        <div class="px-ai-loading-overlay" role="status" aria-live="polite">
          <div class="px-ai-loading-card">
            ${LoadingVideo({ className: "px-loading-video-pose", label: "Đang trích xuất khung xương mẫu" })}
            <strong class="px-thinking-title"><span>AI đang chuẩn bị khung xương mẫu</span><span class="px-thinking-dots" aria-hidden="true"><span></span><span></span><span></span></span></strong>
            <p id="skeletonThinkingText" class="px-thinking-status">Đang nhận diện tư thế từ ảnh xem trước…</p>
            <button type="button" class="btn btn-outline px-ai-cancel-btn" data-action="cancel-skeleton-prepare">Hủy &amp; quay lại chọn pose</button>
          </div>
        </div>
      </div>
    </section>`;
  }

  return `<section class="px-camera-screen ${camera.capturing ? "is-taking-photo" : ""}" id="pxCameraScreen" aria-label="Studio camera">
 <div class="px-camera-viewport ${camera.facing === "user" ? "is-selfie" : ""}" id="captureDropzone">
   ${
     photo ? `<img class="px-camera-photo" src="${photo}" alt="Ảnh vừa chụp"/>`
     : live ?
       `<video id="liveVideo" autoplay muted playsinline aria-label="Hình ảnh trực tiếp từ camera"></video>
       <canvas id="poseSkeletonCanvas" class="px-skeleton-canvas" aria-hidden="true"></canvas>`
     : `<div class="px-camera-empty">${iconMarkup("camera")}<strong>${camera.requesting ? "Đang khởi động camera…" : "Sẵn sàng ghi lại khoảnh khắc"}</strong><p>${camera.requesting ? "Hãy cấp quyền truy cập nếu trình duyệt yêu cầu." : "Đặt điện thoại ổn định, mở camera để bắt đầu."}</p></div>`
   }
   ${
     camera.realtimeCheckEnabled && !photo ?
       `<aside class="px-ref-skeleton-note" aria-label="Khung xương mẫu cố định của tư thế">
     <div class="px-ref-skeleton-head"><span>SKELETON MẪU</span></div>
     <div class="px-ref-skeleton-box"><canvas id="refSkeletonCanvas" aria-hidden="true"></canvas></div>
   </aside>`
     : ""
   }
   ${
     camera.showPoseOverlay && !photo ?
       `<aside class="px-pose-note" aria-label="Ảnh mẫu tư thế đang chọn">
     <div class="px-pose-note-head"><span>${hasAiComposite ? "AI PREVIEW" : "POSE MẪU"}</span><button type="button" class="px-pose-note-close" data-action="toggle-pose-overlay" data-no-icon="true" aria-label="Ẩn ảnh mẫu" title="Ẩn ảnh mẫu">×</button></div>
     <div class="px-pose-note-image">${renderCornerPoseReference(pose)}</div>
   </aside>`
     : ""
   }
   <div class="px-shutter-countdown" id="uxShutterCountdown" hidden aria-live="assertive">3</div>
   <div class="px-camera-chrome">
     <header class="px-camera-top"><button type="button" class="px-camera-back" data-action="back-poses" aria-label="Quay về kho pose">${iconMarkup("arrow-badge-left")}</button>
       <span class="px-camera-stage-label">${safe(state.style)} · ${state.people} người</span>
       ${cameraButton("stop-camera", "camera-off", "Tắt camera", live ? "" : "disabled")}
     </header>
     ${
       live && !photo ?
         `<div class="px-camera-tools">
        <button type="button" class="px-tool-pill ${camera.showPoseOverlay ? "is-active" : ""}" data-action="toggle-pose-overlay" aria-pressed="${camera.showPoseOverlay}">${camera.showPoseOverlay ? "Ẩn pose" : "Hiện pose"}</button>
        <button type="button" class="px-tool-pill ${camera.realtimeCheckEnabled ? "is-active" : ""}" data-action="toggle-realtime-pose" aria-pressed="${camera.realtimeCheckEnabled}">Skeleton ${camera.realtimeCheckEnabled ? "Bật" : "Tắt"}</button>
      </div>
      ${camera.realtimeCheckEnabled ? `<div id="skeletonStatusBadge" class="px-camera-skeleton-status" role="status" aria-live="polite">${camera.skeletonLoading ? `<span class="px-ai-pulse-dot" aria-hidden="true"></span><span>Đang trích xuất khung xương mẫu…</span>` : "Đứng vào khung hình để kiểm tra dáng"}</div>` : ""}`
       : ""
     }
     <div class="px-camera-spacer"></div>
     ${state.retakeNotes.length && !photo ? `<aside class="px-camera-tip"><div><strong>${safe("Gợi ý chụp lại")}</strong><button type="button" data-action="dismiss-retake-notes" aria-label="Đóng gợi ý">×</button></div><p>${state.retakeNotes.slice(0, 2).map(safe).join(" · ")}</p></aside>` : ""}
     <footer class="px-camera-bottom">
      ${
        photo ?
          `<button type="button" class="px-camera-secondary" data-action="retake-camera">Chụp lại</button><button type="button" class="px-camera-approve" data-action="go-results">Xem kết quả ${iconMarkup("arrow-badge-right")}</button>`
        : `
       <span class="px-camera-aux-spacer" aria-hidden="true"></span>
       ${live ? `<button type="button" class="px-shutter px-shutter-tabler" data-action="capture-photo" aria-label="Chụp ảnh" title="Chụp ảnh">${iconMarkup("camera")}</button>` : `<button type="button" class="px-camera-start" data-action="open-camera" ${camera.requesting ? "disabled" : ""}>${iconMarkup("camera")}${camera.requesting ? "Đang mở…" : "Mở camera"}</button>`}
       <button type="button" class="px-camera-aux" data-action="flip-camera" data-no-icon="true" aria-label="Đổi camera trước/sau" title="Đổi camera trước/sau" ${live ? "" : "disabled"}>${iconMarkup("camera-rotate")}</button>`
      }
     </footer>
   </div>
 </div>
 </section>`;
}
