/** Full-viewport detail with a sticky capture CTA. */
import { state, poseList } from "../state.js";
import { poseSVG } from "../art.js";
import { iconMarkup } from "../icons.js";
import { safe } from "../ui.js";
import { PrimaryButton } from "./primitives.js";

export function PoseDetailModal(id) {
  const pose = poseList().find((item) => item.id === id);
  if (!pose) return "";
  const media = pose.previewUrl
    ? `<img class="pose-illustration px-pose-real-img" src="${safe(pose.previewUrl)}" alt="${safe(pose.title)}" />`
    : poseSVG(state.people, pose.variant ?? 0, state.background, state.style);
  const meta = pose.metadata || {};
  const metaChips = [meta.shot, meta.angle, meta.support]
    .filter(Boolean)
    .map((v) => `<span class="px-pose-meta-chip">${safe(String(v).replace(/_/g, " "))}</span>`)
    .join("");
  const cachedPreview = state.aiPreviewByPose?.[id];
  const tipText =
    pose.description ||
    "Quan sát vị trí tay, chân và khoảng cách giữa mọi người. Bạn có thể chỉnh khi chụp.";

  return `<div class="px-detail-head"><div><span class="px-kicker">TƯ THẾ BẠN ĐANG XEM</span><h2>${safe(pose.title)}</h2><p>${state.people} người · ${safe(state.style)}</p>${metaChips ? `<div class="px-pose-meta-chips">${metaChips}</div>` : ""}</div></div>
 <div class="px-detail-art">${media}</div>
 <p class="px-detail-tip">${iconMarkup("sparkles")}${safe(tipText)}</p>
 ${cachedPreview ? `<div class="px-cached-preview-note"><span>✓ Đã có bản ghép thử AI cho pose này</span></div>` : ""}
 <button type="button" class="px-detail-ai-action" data-action="preview-pose" data-id="${safe(id)}">${iconMarkup("eye-spark")} ${cachedPreview ? "Xem lại / Tạo mới bản ghép với ảnh của tôi" : "Thử xem trước với ảnh của tôi"}</button>
 <div class="px-detail-sticky">${PrimaryButton({ label: "Chụp với pose này", action: "select-pose", attrs: `data-id="${safe(id)}"`, icon: "camera" })}</div>`;
}
