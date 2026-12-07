import { decorateIcons } from "./icons.js";
import { LoadingVideo, ensureLoadingVideosPlay } from "./components/LoadingIndicators.js";
/** Shared DOM helpers and accessible feedback/modals. */
export const $ = (selector) => document.querySelector(selector);
export const safe = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        char
      ],
  );
export const dateDisplay = (time) =>
  new Date(time).toLocaleDateString("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  });
let toastTimeout, restoreFocus;
export function toast(message) {
  const target = $("#toast");
  target.textContent = message;
  target.hidden = false;
  clearTimeout(toastTimeout);
  toastTimeout = setTimeout(() => {
    target.hidden = true;
  }, 4500);
}
export function showModal(body, style = "") {
  restoreFocus = document.activeElement;
  $("#modalRoot").innerHTML =
    `<div class="modal-backdrop" data-backdrop="true"><div class="modal ${safe(style)}" role="dialog" aria-modal="true" aria-label="Hộp thoại PoseXimi"><div class="modal-head"><strong>POSEXIMI ♡</strong><button class="icon-btn modal-close" type="button" data-action="modal-close" aria-label="Đóng">×</button></div>${body}</div></div>`;
  decorateIcons($("#modalRoot"));
  ensureLoadingVideosPlay($("#modalRoot"));
  $(".modal-close")?.focus();
}
export function closeModal() {
  $("#modalRoot").innerHTML = "";
  restoreFocus?.focus?.();
}
export function loadingModal(
  title = "Đang xử lý ảnh",
  text = "Đang đối chiếu tư thế mẫu với khung cảnh…",
) {
  showModal(
    `<div class="ai-loading" role="status" aria-live="polite">${LoadingVideo({ className: "px-loading-video-modal", label: title })}<h2 class="px-thinking-title"><span>${safe(title)}</span><span class="px-thinking-dots" aria-hidden="true"><span></span><span></span><span></span></span></h2><p id="aiLoadingMessage" class="px-thinking-status">${safe(text)}</p><button type="button" class="btn btn-outline" data-action="cancel-preview">Hủy xử lý</button></div>`,
    "ai-loading-modal",
  );
}
// Make PWA installation instructions reusable without coupling pwa.js to the app bundle.
if (typeof window !== "undefined") window.PoseXimiShowModal = showModal;
