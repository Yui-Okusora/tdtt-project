/** Full-viewport detail with a sticky capture CTA. */
import { state, poseList } from "../state.js";
import { poseSVG } from "../art.js";
import { safe } from "../ui.js";
import { PrimaryButton } from "./primitives.js";

export function PoseDetailModal(id) {
  const pose = poseList().find((item) => item.id === id);
  if (!pose) return "";
  const previewSrc = state.aiPreviewByPose?.[id] || pose.previewUrl;
  const media = previewSrc
    ? `<img class="pose-illustration px-pose-real-img" src="${safe(previewSrc)}" alt="Tư thế gợi ý" />`
    : poseSVG(state.people, pose.variant ?? 0, state.background, state.style);
  const meta = pose.metadata || {};
  const metaChips = [meta.shot, meta.angle, meta.support]
    .filter(Boolean)
    .map((v) => `<span class="px-pose-meta-chip">${safe(String(v).replace(/_/g, " "))}</span>`)
    .join("");

  return `<div class="px-detail-head"><div><span class="px-kicker">TƯ THẾ BẠN ĐANG XEM</span><p>${state.people} người · ${safe(state.style)}</p>${metaChips ? `<div class="px-pose-meta-chips">${metaChips}</div>` : ""}</div></div>
 <div class="px-detail-art">${media}</div>
 <div class="px-detail-sticky">${PrimaryButton({ label: "Chụp với pose này", action: "select-pose", attrs: `data-id="${safe(id)}"`, icon: "camera" })}</div>`;
}
