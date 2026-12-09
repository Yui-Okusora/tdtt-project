/**
 * Realtime camera pose tracking (CPU YOLO11n-pose + System-1 validate).
 * - Renders the user's realtime live skeleton directly on #poseSkeletonCanvas (green=aligned, red=misaligned).
 * - Renders the fixed pose reference skeleton in crisp white inside the corner #refSkeletonCanvas box.
 */
import { state } from "../state.js";
import { extractPoseSkeleton, validatePoseSkeleton } from "./ai.js";

const MIN_KP_CONF = 0.25;
const TRACK_INTERVAL_MS = 200;
const VALIDATE_INTERVAL_MS = 1000;
const FRAME_MAX_EDGE = 384;

const DEFAULT_BONES = [
  { from: 0, to: 1, id: "0-1" },
  { from: 0, to: 2, id: "0-2" },
  { from: 1, to: 3, id: "1-3" },
  { from: 2, to: 4, id: "2-4" },
  { from: 5, to: 6, id: "5-6" },
  { from: 5, to: 11, id: "5-11" },
  { from: 6, to: 12, id: "6-12" },
  { from: 11, to: 12, id: "11-12" },
  { from: 5, to: 7, id: "5-7" },
  { from: 7, to: 9, id: "7-9" },
  { from: 6, to: 8, id: "6-8" },
  { from: 8, to: 10, id: "8-10" },
  { from: 11, to: 13, id: "11-13" },
  { from: 13, to: 15, id: "13-15" },
  { from: 12, to: 14, id: "12-14" },
  { from: 14, to: 16, id: "14-16" },
];

let activeSession = null;
let offscreenCanvas = null;

function getOffscreenCanvas() {
  if (!offscreenCanvas && typeof document !== "undefined") {
    offscreenCanvas = document.createElement("canvas");
  }
  return offscreenCanvas;
}

function clearCanvas(canvas) {
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
}

function mapCoverPoint(nx, ny, videoW, videoH, canvasW, canvasH) {
  const scale = Math.max(canvasW / Math.max(1, videoW), canvasH / Math.max(1, videoH));
  const drawnW = videoW * scale;
  const drawnH = videoH * scale;
  const offsetX = (canvasW - drawnW) / 2;
  const offsetY = (canvasH - drawnH) / 2;
  return [nx * drawnW + offsetX, ny * drawnH + offsetY];
}

function buildContainProjector(refSkeleton, canvasW, canvasH) {
  const persons = refSkeleton?.persons || [];
  const visiblePts = [];
  for (const person of persons) {
    for (const kp of person.keypoints || []) {
      if (kp && kp[2] >= MIN_KP_CONF) {
        visiblePts.push([kp[0], kp[1]]);
      }
    }
  }
  const pad = Math.min(canvasW, canvasH) * 0.12;
  const boxW = Math.max(1, canvasW - pad * 2);
  const boxH = Math.max(1, canvasH - pad * 2);
  const imgW = Math.max(1, Number(refSkeleton?.image_width) || 3);
  const imgH = Math.max(1, Number(refSkeleton?.image_height) || 4);

  if (!visiblePts.length) {
    const scale = Math.min(boxW / imgW, boxH / imgH);
    const drawnW = imgW * scale;
    const drawnH = imgH * scale;
    const ox = pad + (boxW - drawnW) / 2;
    const oy = pad + (boxH - drawnH) / 2;
    return (nx, ny) => [ox + nx * drawnW, oy + ny * drawnH];
  }

  let minX = 1, maxX = 0, minY = 1, maxY = 0;
  for (const [x, y] of visiblePts) {
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
  }
  const spanW = Math.max((maxX - minX) * imgW, imgW * 0.16);
  const spanH = Math.max((maxY - minY) * imgH, imgH * 0.22);
  const scale = Math.min(boxW / spanW, boxH / spanH);
  const drawnW = spanW * scale;
  const drawnH = spanH * scale;
  const ox = pad + (boxW - drawnW) / 2;
  const oy = pad + (boxH - drawnH) / 2;
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;

  return (nx, ny) => [
    ox + drawnW / 2 + (nx - cx) * imgW * scale,
    oy + drawnH / 2 + (ny - cy) * imgH * scale,
  ];
}

/**
 * Draws the fixed white pose reference skeleton inside the corner #refSkeletonCanvas box.
 */
export function renderReferenceSkeletonThumb(refSkeleton) {
  if (typeof document === "undefined") return;
  const canvas = document.querySelector("#refSkeletonCanvas");
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const targetW = Math.max(1, Math.round(rect.width || canvas.clientWidth || 140));
  const targetH = Math.max(1, Math.round(rect.height || canvas.clientHeight || 186));
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.clearRect(0, 0, targetW, targetH);

  const persons = refSkeleton?.persons;
  if (!Array.isArray(persons) || !persons.length) return;
  const bones =
    Array.isArray(refSkeleton.bones) && refSkeleton.bones.length
      ? refSkeleton.bones
      : DEFAULT_BONES;
  const project = buildContainProjector(refSkeleton, targetW, targetH);

  ctx.save();
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  for (const person of persons) {
    const kps = person.keypoints;
    if (!Array.isArray(kps) || kps.length < 17) continue;
    for (const bone of bones) {
      const kpA = kps[bone.from];
      const kpB = kps[bone.to];
      if (!kpA || !kpB || kpA[2] < MIN_KP_CONF || kpB[2] < MIN_KP_CONF) continue;
      const [x1, y1] = project(kpA[0], kpA[1]);
      const [x2, y2] = project(kpB[0], kpB[1]);
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 2.6;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }
    for (const kp of kps) {
      if (!kp || kp[2] < MIN_KP_CONF) continue;
      const [px, py] = project(kp[0], kp[1]);
      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.arc(px, py, 2.5, 0, Math.PI * 2);
      ctx.fill();
    }
  }
  ctx.restore();
}

/**
 * Draws the user's realtime skeleton directly onto #poseSkeletonCanvas with green/red bones.
 */
function drawLiveUserSkeleton(canvas, video, liveSkeleton, validation) {
  if (!canvas || !video || !video.videoWidth || !video.videoHeight) return;
  const rect = canvas.getBoundingClientRect();
  const targetW = Math.max(1, Math.round(rect.width || canvas.clientWidth || video.clientWidth || 640));
  const targetH = Math.max(1, Math.round(rect.height || canvas.clientHeight || video.clientHeight || 480));
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }

  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.clearRect(0, 0, targetW, targetH);

  const persons = liveSkeleton?.persons;
  if (!Array.isArray(persons) || !persons.length) return;

  const bones =
    Array.isArray(liveSkeleton.bones) && liveSkeleton.bones.length
      ? liveSkeleton.bones
      : DEFAULT_BONES;
  const liveStatuses = Array.isArray(validation?.live_person_bone_status)
    ? validation.live_person_bone_status
    : null;
  const fallbackBoneStatus = validation?.bone_status || null;

  ctx.save();
  ctx.lineCap = "round";
  ctx.lineJoin = "round";

  persons.forEach((person, pIdx) => {
    const kps = person.keypoints;
    if (!Array.isArray(kps) || kps.length < 17) return;
    const boneStatus = liveStatuses?.[pIdx] || fallbackBoneStatus;
    const hasVerdict =
      boneStatus && typeof boneStatus === "object" && Object.keys(boneStatus).length > 0;

    for (const bone of bones) {
      const kpA = kps[bone.from];
      const kpB = kps[bone.to];
      if (!kpA || !kpB || kpA[2] < MIN_KP_CONF || kpB[2] < MIN_KP_CONF) continue;

      const [x1, y1] = mapCoverPoint(kpA[0], kpA[1], video.videoWidth, video.videoHeight, targetW, targetH);
      const [x2, y2] = mapCoverPoint(kpB[0], kpB[1], video.videoWidth, video.videoHeight, targetW, targetH);

      const isOk = hasVerdict ? boneStatus[bone.id] : null;
      const stroke = isOk === true
        ? "#22c55e"
        : isOk === false
          ? "#ef4444"
          : "rgba(255, 255, 255, 0.85)";

      ctx.strokeStyle = "rgba(15, 12, 18, 0.55)";
      ctx.lineWidth = 7;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();

      ctx.strokeStyle = stroke;
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }

    for (const kp of kps) {
      if (!kp || kp[2] < MIN_KP_CONF) continue;
      const [px, py] = mapCoverPoint(kp[0], kp[1], video.videoWidth, video.videoHeight, targetW, targetH);
      ctx.fillStyle = "#ffffff";
      ctx.strokeStyle = "rgba(15, 12, 18, 0.75)";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(px, py, 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
  });

  ctx.restore();
}

async function captureVideoFrameBlob(video, mirror) {
  if (!video || !video.videoWidth || !video.videoHeight || video.readyState < 2) {
    return null;
  }
  const canvas = getOffscreenCanvas();
  if (!canvas) return null;
  const scale = Math.min(1, FRAME_MAX_EDGE / Math.max(video.videoWidth, video.videoHeight));
  const w = Math.max(64, Math.round(video.videoWidth * scale));
  const h = Math.max(64, Math.round(video.videoHeight * scale));
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.save();
  if (mirror) {
    ctx.translate(w, 0);
    ctx.scale(-1, 1);
  }
  ctx.drawImage(video, 0, 0, w, h);
  ctx.restore();
  return await new Promise((resolve) =>
    canvas.toBlob((blob) => resolve(blob), "image/jpeg", 0.75),
  );
}

function updateStatusBanner(statusEl, { loading, liveSkeleton, validation, error }) {
  if (!statusEl) return;
  if (!state.camera.realtimeCheckEnabled) {
    statusEl.hidden = true;
    return;
  }
  statusEl.hidden = false;
  statusEl.classList.remove("is-all-ok", "is-adjust");

  if (loading) {
    statusEl.innerHTML = `<span class="px-ai-pulse-dot" aria-hidden="true"></span><span>Đang trích xuất khung xương mẫu…</span>`;
    return;
  }
  if (error) {
    statusEl.textContent = error;
    return;
  }
  if (!liveSkeleton || !liveSkeleton.person_count) {
    statusEl.textContent = "Đứng vào khung hình để kiểm tra dáng";
    return;
  }
  if (validation?.all_correct) {
    statusEl.classList.add("is-all-ok");
    statusEl.innerHTML = `<span class="px-skeleton-dot is-green"></span><span>Tư thế khớp chuẩn! Sẵn sàng chụp</span>`;
    return;
  }
  if (validation && (validation.live_person_bone_status || validation.bone_status)) {
    statusEl.classList.add("is-adjust");
    statusEl.innerHTML = `<span class="px-skeleton-dot is-green"></span><span>Đúng</span><span class="px-skeleton-dot is-red"></span><span>Chỉnh theo khung trắng</span>`;
    return;
  }
  statusEl.textContent = "Đang theo dõi khung xương…";
}

export async function ensureReferenceSkeleton(poseId, previewImage, peopleCount, { signal, onLoadingChange } = {}) {
  if (!poseId || !previewImage) return null;
  if (state.poseSkeletonByPose?.[poseId]) {
    state.camera.skeletonLoading = false;
    onLoadingChange?.(false);
    return state.poseSkeletonByPose[poseId];
  }

  let slowTimer = setTimeout(() => {
    if (!signal?.aborted) {
      state.camera.skeletonLoading = true;
      onLoadingChange?.(true);
    }
  }, 200);

  try {
    const skeleton = await extractPoseSkeleton({
      image: previewImage,
      peopleCount,
      signal,
      timeoutMs: 25_000,
    });
    if (!signal?.aborted && skeleton) {
      state.poseSkeletonByPose = { ...state.poseSkeletonByPose, [poseId]: skeleton };
    }
    return skeleton;
  } finally {
    clearTimeout(slowTimer);
    if (!signal?.aborted) {
      state.camera.skeletonLoading = false;
      onLoadingChange?.(false);
    }
  }
}

export function stopRealtimePoseCheck({ keepRefThumb = false } = {}) {
  if (activeSession) {
    activeSession.stopped = true;
    activeSession.controller.abort();
    clearTimeout(activeSession.trackTimer);
    clearTimeout(activeSession.validateTimer);
    if (typeof window !== "undefined" && activeSession.onResize) {
      window.removeEventListener("resize", activeSession.onResize);
    }
    activeSession = null;
  }
  state.camera.skeletonLoading = false;
  if (typeof document !== "undefined") {
    clearCanvas(document.querySelector("#poseSkeletonCanvas"));
    if (!keepRefThumb) {
      clearCanvas(document.querySelector("#refSkeletonCanvas"));
    }
    const statusEl = document.querySelector("#skeletonStatusBadge");
    if (statusEl) statusEl.hidden = true;
  }
}

export function startRealtimePoseCheck({ poseId, previewImage, peopleCount }) {
  stopRealtimePoseCheck({ keepRefThumb: true });
  if (
    !state.camera.realtimeCheckEnabled ||
    !state.camera.stream ||
    state.page !== "capture" ||
    state.capturedPhoto ||
    !poseId ||
    !previewImage
  ) {
    return;
  }

  const controller = new AbortController();
  const session = {
    stopped: false,
    controller,
    trackTimer: null,
    validateTimer: null,
    onResize: null,
    refSkeleton: state.poseSkeletonByPose?.[poseId] || null,
    liveSkeleton: null,
    validation: null,
    validateInFlight: false,
    error: null,
  };
  activeSession = session;

  const getVideo = () => document.querySelector("#liveVideo");
  const getCanvas = () => document.querySelector("#poseSkeletonCanvas");
  const getStatusEl = () => document.querySelector("#skeletonStatusBadge");

  const refreshOverlay = () => {
    if (session.stopped) return;
    if (session.refSkeleton) {
      renderReferenceSkeletonThumb(session.refSkeleton);
    }
    drawLiveUserSkeleton(
      getCanvas(),
      getVideo(),
      session.liveSkeleton,
      session.validation,
    );
    updateStatusBanner(getStatusEl(), {
      loading: state.camera.skeletonLoading,
      liveSkeleton: session.liveSkeleton,
      validation: session.validation,
      error: session.error,
    });
  };

  if (typeof window !== "undefined") {
    session.onResize = () => refreshOverlay();
    window.addEventListener("resize", session.onResize);
  }

  void ensureReferenceSkeleton(poseId, previewImage, peopleCount, {
    signal: controller.signal,
    onLoadingChange: () => refreshOverlay(),
  })
    .then((skel) => {
      if (session.stopped || controller.signal.aborted) return;
      session.refSkeleton = skel;
      refreshOverlay();
    })
    .catch((err) => {
      if (session.stopped || err?.name === "AbortError") return;
      session.error = "Chưa kết nối được dịch vụ YOLO pose";
      refreshOverlay();
    });

  const runValidateStep = async () => {
    if (session.stopped || controller.signal.aborted) return;
    if (
      !session.validateInFlight &&
      session.refSkeleton &&
      session.liveSkeleton &&
      session.liveSkeleton.person_count > 0
    ) {
      session.validateInFlight = true;
      try {
        const res = await validatePoseSkeleton({
          referenceSkeleton: session.refSkeleton,
          liveSkeleton: session.liveSkeleton,
          peopleCount,
          signal: controller.signal,
        });
        if (!session.stopped && !controller.signal.aborted) {
          session.validation = res;
          session.error = null;
          refreshOverlay();
        }
      } catch (err) {
        if (!session.stopped && err?.name !== "AbortError") {
          // Keep showing live skeleton even if System-1 validate is busy
        }
      } finally {
        session.validateInFlight = false;
      }
    }
    if (!session.stopped && !controller.signal.aborted) {
      session.validateTimer = setTimeout(runValidateStep, VALIDATE_INTERVAL_MS);
    }
  };

  const runTrackStep = async () => {
    if (session.stopped || controller.signal.aborted) return;
    if (
      state.page !== "capture" ||
      !state.camera.stream ||
      state.capturedPhoto ||
      !state.camera.realtimeCheckEnabled
    ) {
      stopRealtimePoseCheck();
      return;
    }

    try {
      const video = getVideo();
      const frameBlob = await captureVideoFrameBlob(
        video,
        state.camera.facing === "user",
      );
      if (frameBlob && !session.stopped && !controller.signal.aborted) {
        const skel = await extractPoseSkeleton({
          image: frameBlob,
          peopleCount,
          signal: controller.signal,
          timeoutMs: 12_000,
        });
        if (!session.stopped && !controller.signal.aborted) {
          session.liveSkeleton = skel;
          if (skel?.person_count === 0) {
            session.validation = null;
          }
          session.error = null;
          refreshOverlay();
        }
      }
    } catch (err) {
      if (!session.stopped && err?.name !== "AbortError") {
        session.error = err.message || "YOLO pose tạm thời không khả dụng";
        refreshOverlay();
      }
    }

    if (!session.stopped && !controller.signal.aborted) {
      session.trackTimer = setTimeout(runTrackStep, TRACK_INTERVAL_MS);
    }
  };

  refreshOverlay();
  session.trackTimer = setTimeout(runTrackStep, 120);
  session.validateTimer = setTimeout(runValidateStep, 450);
}
