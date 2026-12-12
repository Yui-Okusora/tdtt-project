/**
 * Realtime camera pose tracking (CPU YOLO11n-pose + System-1 validate).
 * - Renders the static pose reference skeleton centered (contain) on #poseSkeletonCanvas.
 * - Hides the user's realtime live skeleton while running background validation.
 * - Colors each reference bone green (#22c55e) or red (#ef4444) from validation verdicts.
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
  const padX = Math.max(24, canvasW * 0.10);
  const padTop = canvasH >= 360 ? Math.max(108, canvasH * 0.16) : canvasH * 0.12;
  const padBottom = canvasH >= 360 ? Math.max(120, canvasH * 0.18) : canvasH * 0.12;
  const boxW = Math.max(1, canvasW - padX * 2);
  const boxH = Math.max(1, canvasH - padTop - padBottom);
  const imgW = Math.max(1, Number(refSkeleton?.image_width) || 3);
  const imgH = Math.max(1, Number(refSkeleton?.image_height) || 4);

  if (!visiblePts.length) {
    const scale = Math.min(boxW / imgW, boxH / imgH);
    const drawnW = imgW * scale;
    const drawnH = imgH * scale;
    const ox = padX + (boxW - drawnW) / 2;
    const oy = padTop + (boxH - drawnH) / 2;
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
  const ox = padX + (boxW - drawnW) / 2;
  const oy = padTop + (boxH - drawnH) / 2;
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;

  return (nx, ny) => [
    ox + drawnW / 2 + (nx - cx) * imgW * scale,
    oy + drawnH / 2 + (ny - cy) * imgH * scale,
  ];
}

/**
 * Draws the fixed pose reference skeleton centered directly on #poseSkeletonCanvas
 * and applies green/red validation verdicts without rendering the user's live skeleton.
 */
function drawStaticReferenceSkeleton(canvas, refSkeleton, validation) {
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const targetW = Math.max(1, Math.round(rect.width || canvas.clientWidth || canvas.parentElement?.clientWidth || 640));
  const targetH = Math.max(1, Math.round(rect.height || canvas.clientHeight || canvas.parentElement?.clientHeight || 480));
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
  const refStatuses = Array.isArray(validation?.person_bone_status)
    ? validation.person_bone_status
    : null;
  const fallbackBoneStatus = validation?.bone_status || null;

  ctx.save();
  ctx.lineCap = "round";
  ctx.lineJoin = "round";

  persons.forEach((person, pIdx) => {
    const kps = person.keypoints;
    if (!Array.isArray(kps) || kps.length < 17) return;
    const boneStatus = refStatuses?.[pIdx] || fallbackBoneStatus;
    const hasVerdict =
      boneStatus && typeof boneStatus === "object" && Object.keys(boneStatus).length > 0;

    for (const bone of bones) {
      const kpA = kps[bone.from];
      const kpB = kps[bone.to];
      if (!kpA || !kpB || kpA[2] < MIN_KP_CONF || kpB[2] < MIN_KP_CONF) continue;

      const [x1, y1] = project(kpA[0], kpA[1]);
      const [x2, y2] = project(kpB[0], kpB[1]);

      const isOk = hasVerdict ? boneStatus[bone.id] : null;
      const stroke = isOk === true
        ? "#22c55e"
        : isOk === false
          ? "#ef4444"
          : "rgba(255, 255, 255, 0.85)";

      ctx.strokeStyle = "rgba(15, 12, 18, 0.58)";
      ctx.lineWidth = 7.5;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();

      ctx.strokeStyle = stroke;
      ctx.lineWidth = 4.2;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }

    for (const kp of kps) {
      if (!kp || kp[2] < MIN_KP_CONF) continue;
      const [px, py] = project(kp[0], kp[1]);
      ctx.fillStyle = "#ffffff";
      ctx.strokeStyle = "rgba(15, 12, 18, 0.75)";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(px, py, 4.2, 0, Math.PI * 2);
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

function updateStatusBanner(statusEl, { loading, liveSkeleton, validation, peopleCount, error }) {
  if (!statusEl) return;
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
  const expected = Number(peopleCount) || Number(validation?.expected_people) || null;
  const detected = Number(liveSkeleton.person_count) || 0;
  if (expected && detected !== expected) {
    statusEl.classList.add("is-adjust");
    statusEl.innerHTML = `<span class="px-skeleton-dot is-red"></span><span>Cần ${expected} người (hiện có ${detected}) · Chỉnh theo khung</span>`;
    return;
  }
  if (validation?.all_correct) {
    statusEl.classList.add("is-all-ok");
    statusEl.innerHTML = `<span class="px-skeleton-dot is-green"></span><span>Tư thế khớp chuẩn! Sẵn sàng chụp</span>`;
    return;
  }
  if (validation && (validation.person_bone_status || validation.bone_status)) {
    statusEl.classList.add("is-adjust");
    statusEl.innerHTML = `<span class="px-skeleton-dot is-green"></span><span>Đúng</span><span class="px-skeleton-dot is-red"></span><span>Chỉnh theo khung xương mẫu</span>`;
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

export function stopRealtimePoseCheck() {
  if (activeSession) {
    activeSession.stopped = true;
    activeSession.controller.abort();
    clearTimeout(activeSession.trackTimer);
    clearTimeout(activeSession.validateTimer);
    if (typeof window !== "undefined" && activeSession.onResize) {
      window.removeEventListener("resize", activeSession.onResize);
    }
    if (activeSession.videoEl && activeSession.onVideoReady) {
      activeSession.videoEl.removeEventListener("loadeddata", activeSession.onVideoReady);
    }
    activeSession = null;
  }
  state.camera.skeletonLoading = false;
  if (typeof document !== "undefined") {
    clearCanvas(document.querySelector("#poseSkeletonCanvas"));
    const statusEl = document.querySelector("#skeletonStatusBadge");
    if (statusEl) statusEl.hidden = true;
  }
}

export function startRealtimePoseCheck({ poseId, previewImage, peopleCount }) {
  stopRealtimePoseCheck();
  if (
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
    videoEl: null,
    onVideoReady: null,
    refSkeleton: state.poseSkeletonByPose?.[poseId] || null,
    liveSkeleton: null,
    validation: null,
    trackInFlight: false,
    validateInFlight: false,
    error: null,
  };
  activeSession = session;

  const getVideo = () => document.querySelector("#liveVideo");
  const getCanvas = () => document.querySelector("#poseSkeletonCanvas");
  const getStatusEl = () => document.querySelector("#skeletonStatusBadge");

  const refreshOverlay = () => {
    if (session.stopped) return;
    drawStaticReferenceSkeleton(
      getCanvas(),
      session.refSkeleton,
      session.validation,
    );
    updateStatusBanner(getStatusEl(), {
      loading: state.camera.skeletonLoading,
      liveSkeleton: session.liveSkeleton,
      validation: session.validation,
      peopleCount,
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
      if (
        skel &&
        session.liveSkeleton?.person_count > 0 &&
        !session.validation &&
        !session.validateInFlight
      ) {
        clearTimeout(session.validateTimer);
        void runValidateStep();
      }
    })
    .catch((err) => {
      if (session.stopped || err?.name === "AbortError") return;
      session.error = "Tạm thời chưa thể tải khung xương mẫu";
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
    if (session.stopped || controller.signal.aborted || session.trackInFlight) return;
    if (
      state.page !== "capture" ||
      !state.camera.stream ||
      state.capturedPhoto
    ) {
      stopRealtimePoseCheck();
      return;
    }

    session.trackInFlight = true;
    let gotFrame = false;
    try {
      const video = getVideo();
      const frameBlob = await captureVideoFrameBlob(
        video,
        state.camera.facing === "user",
      );
      if (frameBlob && !session.stopped && !controller.signal.aborted) {
        gotFrame = true;
        const skel = await extractPoseSkeleton({
          image: frameBlob,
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
          if (
            skel?.person_count > 0 &&
            session.refSkeleton &&
            !session.validation &&
            !session.validateInFlight
          ) {
            clearTimeout(session.validateTimer);
            void runValidateStep();
          }
        }
      }
    } catch (err) {
      if (!session.stopped && err?.name !== "AbortError") {
        session.error = "Tính năng theo dõi khung xương tạm thời gián đoạn";
        refreshOverlay();
      }
    } finally {
      session.trackInFlight = false;
    }

    if (!session.stopped && !controller.signal.aborted) {
      session.trackTimer = setTimeout(runTrackStep, gotFrame ? TRACK_INTERVAL_MS : 80);
    }
  };

  refreshOverlay();
  const initialVideo = getVideo();
  if (initialVideo && initialVideo.readyState >= 2 && initialVideo.videoWidth > 0) {
    session.trackTimer = setTimeout(runTrackStep, 0);
  } else {
    if (initialVideo) {
      session.videoEl = initialVideo;
      session.onVideoReady = () => {
        if (session.stopped || controller.signal.aborted) return;
        clearTimeout(session.trackTimer);
        void runTrackStep();
      };
      initialVideo.addEventListener("loadeddata", session.onVideoReady, { once: true });
    }
    session.trackTimer = setTimeout(runTrackStep, 80);
  }
  session.validateTimer = setTimeout(runValidateStep, 450);
}
