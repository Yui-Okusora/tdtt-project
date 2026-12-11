/**
 * PoseXimi AI Pipeline Client
 * Links frontend stages directly to backend FastAPI endpoints (`pose_pipeline_plugin.py`):
 *  - Stage 1: POST /api/v1/pose-candidates (System-1 validation + VLM scene analysis + pgvector RAG + reranker)
 *  - Stage 2: POST /api/v1/preview (Guided image composite generation)
 *  - Stage 3: POST /api/v1/similarity (System-1 post-capture similarity scoring)
 */
export const API_CONFIG = {
  baseUrl: (typeof window !== "undefined" && window.POSEXIMI_AI_BASE_URL) || "",
  candidatesEndpoint: "/api/v1/pose-candidates",
  validateEndpoint: "/api/v1/validate-upload",
  previewEndpoint: "/api/v1/preview",
  similarityEndpoint: "/api/v1/similarity",
  poseSkeletonEndpoint: "/api/v1/pose-skeleton",
  validateSkeletonEndpoint: "/api/v1/validate-skeleton",
  healthEndpoint: "/api/v1/health",
  candidatesTimeoutMs: 180_000,
  previewTimeoutMs: 600_000,
  similarityTimeoutMs: 120_000,
  similarityPassThreshold: 70,
  similarityPoseMinThreshold: 70,
};

export class AIBackendError extends Error {
  constructor(message, { status = 0, detail = null } = {}) {
    super(message);
    this.name = "AIBackendError";
    this.status = status;
    this.detail = detail;
  }
}

function resolveUrl(endpoint) {
  const prefix = String(API_CONFIG.baseUrl || "").replace(/\/$/, "");
  return `${prefix}${endpoint}`;
}

/** Converts a data:image/...;base64,... URL or relative/HTTP image URL into a binary Blob. */
export async function imageSourceToBlob(source) {
  if (source instanceof Blob) return source;
  if (typeof source !== "string" || !source.trim()) {
    throw new AIBackendError("Thiếu dữ liệu ảnh đầu vào.");
  }
  if (source.startsWith("data:")) {
    const commaIdx = source.indexOf(",");
    if (commaIdx === -1) throw new AIBackendError("Dữ liệu ảnh không hợp lệ.");
    const header = source.slice(5, commaIdx);
    const mime = header.split(";")[0] || "image/jpeg";
    const binary = atob(source.slice(commaIdx + 1));
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return new Blob([bytes], { type: mime });
  }
  const res = await fetch(source);
  if (!res.ok) throw new AIBackendError("Không tải được ảnh tham chiếu.");
  return await res.blob();
}

function b64ToImageDataUrl(b64) {
  if (typeof b64 !== "string" || !b64.trim()) {
    throw new AIBackendError("Chưa thể tạo ảnh xem trước. Vui lòng thử lại.");
  }
  if (b64.startsWith("data:image/")) return b64;
  const mime = b64.startsWith("iVBOR")
    ? "image/png"
    : b64.startsWith("UklGR")
      ? "image/webp"
      : "image/jpeg";
  return `data:${mime};base64,${b64}`;
}

function formatUserAiError(status, code, retryAfter) {
  if (status === 503 && (code === "AI_BUSY" || !code)) {
    return `Hệ thống AI đang bận. Vui lòng thử lại${retryAfter ? ` sau ${retryAfter} giây` : " sau ít phút"}.`;
  }
  if (status === 401) {
    return "Vui lòng đăng nhập để tiếp tục sử dụng.";
  }
  if (status === 413) {
    return "Ảnh tải lên quá lớn. Vui lòng chọn ảnh nhỏ hơn.";
  }
  if (status === 422) {
    return "Ảnh đầu vào chưa phù hợp. Vui lòng thử lại với ảnh khác.";
  }
  if (status === 504) {
    return "Hệ thống xử lý quá lâu. Vui lòng thử lại sau.";
  }
  return "Hệ thống AI tạm thời gặp sự cố. Vui lòng thử lại sau.";
}

async function postFormData(endpoint, formData, { signal, timeoutMs = 180_000 } = {}) {
  const timeout = new AbortController();
  const timer = setTimeout(
    () => timeout.abort(new Error(`AI xử lý quá thời gian ${Math.round(timeoutMs / 1000)} giây.`)),
    timeoutMs,
  );
  const combined = AbortSignal.any
    ? AbortSignal.any([timeout.signal, ...(signal ? [signal] : [])])
    : timeout.signal;
  const onAbort = () => timeout.abort(signal?.reason || new Error("Người dùng đã hủy."));
  if (!AbortSignal.any && signal) signal.addEventListener("abort", onAbort, { once: true });

  try {
    const response = await fetch(resolveUrl(endpoint), {
      method: "POST",
      body: formData,
      signal: combined,
      cache: "no-store",
    });

    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }

    if (!response.ok) {
      const detail = data?.detail ?? data;
      const code = detail?.code ?? data?.code;
      const retryAfter = response.headers.get("Retry-After");
      const msg = formatUserAiError(response.status, code, retryAfter);
      throw new AIBackendError(msg, { status: response.status, detail });
    }

    if (!data || typeof data !== "object") {
      throw new AIBackendError("Hệ thống xử lý chưa hoàn tất. Vui lòng thử lại.");
    }
    return data;
  } catch (error) {
    if (error instanceof AIBackendError) throw error;
    if (timeout.signal.aborted && !signal?.aborted) {
      throw new AIBackendError("AI xử lý quá lâu. Vui lòng thử lại.");
    }
    if (signal?.aborted) {
      throw new DOMException("Đã hủy thao tác.", "AbortError");
    }
    throw new AIBackendError(
      "Không thể kết nối tới hệ thống. Vui lòng kiểm tra mạng và thử lại.",
    );
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener?.("abort", onAbort);
  }
}

/**
 * Stage 1: Validate inputs (System-1), analyze scene & subjects (VLM),
 * and retrieve ranked pose templates (pgvector + bge-reranker-v2-m3).
 */
export async function fetchPoseCandidates({
  backgroundImage,
  peopleImage,
  people,
  style,
  topK = 12,
  includePoseImages = true,
  signal,
}) {
  const [bgBlob, subjBlob] = await Promise.all([
    imageSourceToBlob(backgroundImage),
    imageSourceToBlob(peopleImage),
  ]);

  const form = new FormData();
  form.append("background", bgBlob, "background.jpg");
  form.append("subject", subjBlob, "subject.jpg");
  if (people != null) form.append("people_count", String(people));
  if (style) form.append("target_style", String(style));
  if (topK != null) form.append("top_k", String(topK));
  form.append("include_pose_images", includePoseImages ? "true" : "false");

  return await postFormData(API_CONFIG.candidatesEndpoint, form, {
    signal,
    timeoutMs: API_CONFIG.candidatesTimeoutMs,
  });
}

/** Backwards-compatible helper returning ranked pose filenames/IDs. */
export async function loadRecommendations({ people, style, backgroundImage, peopleImage, signal }) {
  try {
    const res = await fetchPoseCandidates({
      backgroundImage,
      peopleImage,
      people,
      style,
      topK: 12,
      includePoseImages: true,
      signal,
    });
    return Array.isArray(res.candidate_poses)
      ? res.candidate_poses.map((c) => c.filename).filter(Boolean)
      : null;
  } catch {
    return null;
  }
}

/**
 * Stage 2: Generate composite preview image for the selected pose template.
 */
export async function previewPose({
  poseId,
  selectedPoseFilename,
  people,
  style,
  backgroundImage,
  peopleImage,
  analysis,
  cfgScale = 1.0,
  steps = 16,
  maxEdge = 1024,
  signal,
}) {
  const filename = selectedPoseFilename || poseId;
  if (!filename) {
    throw new AIBackendError("Chưa xác định được mẫu pose để tạo ảnh xem trước.");
  }

  const [bgBlob, subjBlob] = await Promise.all([
    imageSourceToBlob(backgroundImage),
    imageSourceToBlob(peopleImage),
  ]);

  const form = new FormData();
  form.append("background", bgBlob, "background.jpg");
  form.append("subject", subjBlob, "subject.jpg");
  form.append("selected_pose_filename", String(filename));
  if (analysis && typeof analysis === "object") {
    form.append("analysis_json", JSON.stringify(analysis));
  }
  if (style) form.append("target_style", String(style));
  form.append("cfg_scale", String(cfgScale));
  if (steps != null) form.append("steps", String(steps));
  form.append("max_edge", String(maxEdge));

  const data = await postFormData(API_CONFIG.previewEndpoint, form, {
    signal,
    timeoutMs: API_CONFIG.previewTimeoutMs,
  });

  const imageUrl = b64ToImageDataUrl(data.image_b64 || data.imageBase64 || data.imageUrl);
  return {
    imageUrl,
    selectedPoseFilename: data.selected_pose_filename || filename,
    fabricatedPrompt: data.fabricated_prompt || "",
    timingsSec: data.timings_sec || {},
  };
}

/** Reduce transfer size while keeping the original full-resolution gallery image untouched.
 * Python applies a second, stricter resize before D1-Omni inference.
 */
export async function compactSimilarityImage(source, { maxEdge = 512, quality = 0.85 } = {}) {
  const blob = await imageSourceToBlob(source);
  if (typeof createImageBitmap !== "function" || typeof document === "undefined") return blob;
  let bitmap;
  try {
    bitmap = await createImageBitmap(blob);
    const scale = Math.min(1, maxEdge / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const optimized = await new Promise((resolve, reject) =>
      canvas.toBlob((result) => result ? resolve(result) : reject(new Error("Không thể nén ảnh.")), "image/jpeg", quality),
    );
    return optimized;
  } catch (error) {
    console.warn("Similarity upload optimization unavailable:", error);
    return blob; // Python still resizes before inference.
  } finally {
    bitmap?.close?.();
  }
}

/**
 * Normalize and enforce fail-closed similarity thresholds on the client side.
 */
export function normalizeSimilarityResult(data) {
  if (!data || typeof data !== "object") return data;
  const rawAnswers = data.raw_answers || {};
  const breakdown = { ...(data.breakdown || {}) };

  const threshold = Math.max(
    Number(data.threshold) || 0,
    API_CONFIG.similarityPassThreshold,
  );
  const poseMin = API_CONFIG.similarityPoseMinThreshold;

  const rawHasPersonChoice = String(
    rawAnswers?.has_person_in_captured?.choice ?? "",
  )
    .trim()
    .toLowerCase();
  const hasPerson = data.has_person !== false && rawHasPersonChoice !== "no";

  const rawCountChoice = String(
    rawAnswers?.subject_count_match?.choice ?? "",
  )
    .trim()
    .toLowerCase();
  const subjectCountMatch =
    hasPerson && data.subject_count_match !== false && rawCountChoice !== "no";

  let poseScore = Number(breakdown.pose_alignment) || 0;
  let framingScore = Number(breakdown.framing_and_angle) || 0;
  const sceneScore = Number(breakdown.scene_and_background) || 0;
  let overallScore = Number(breakdown.overall_visual_match) || 0;
  let similarityScore = Number(data.similarity_score) || 0;
  let gateReason = data.gate_reason || null;

  if (!hasPerson) {
    poseScore = 0;
    framingScore = 0;
    overallScore = 0;
    similarityScore = Math.min(similarityScore, 10);
    gateReason = gateReason || "no_person_detected";
  } else if (!subjectCountMatch) {
    poseScore = Math.min(poseScore, 35);
    similarityScore = Math.min(similarityScore, 45);
    gateReason = gateReason || "subject_count_mismatch";
  } else if (similarityScore >= threshold && poseScore < poseMin) {
    gateReason = gateReason || "pose_below_minimum";
  }

  const passed =
    Boolean(data.passed) &&
    hasPerson &&
    subjectCountMatch &&
    similarityScore >= threshold &&
    poseScore >= poseMin;

  const coachingTitle =
    typeof data.coaching_title === "string" && data.coaching_title.trim()
      ? data.coaching_title.trim()
      : null;
  const coachingTips = Array.isArray(data.coaching_tips)
    ? data.coaching_tips.map((t) => String(t || "").trim()).filter(Boolean)
    : [];

  return {
    ...data,
    similarity_score:
      Math.round(Math.max(0, Math.min(100, similarityScore)) * 10) / 10,
    passed,
    threshold,
    has_person: hasPerson,
    subject_count_match: subjectCountMatch,
    gate_reason: passed ? null : gateReason,
    coaching_title: coachingTitle,
    coaching_tips: coachingTips,
    breakdown: {
      ...breakdown,
      pose_alignment: poseScore,
      framing_and_angle: framingScore,
      scene_and_background: sceneScore,
      overall_visual_match: overallScore,
    },
  };
}

/**
 * Stage 3: Score visual & posture similarity (0-100%) between the target preview/pose
 * and the user's captured photograph using System-1 (`d1-omni-2b`).
 */
export async function evaluateCaptureSimilarity({
  previewImage,
  capturedImage,
  expectedPeople,
  referenceMode,
  signal,
}) {
  const [prevBlob, capBlob] = await Promise.all([
    compactSimilarityImage(previewImage),
    compactSimilarityImage(capturedImage),
  ]);

  const form = new FormData();
  form.append("preview_image", prevBlob, "preview.jpg");
  form.append("captured_image", capBlob, "captured.jpg");
  if (expectedPeople != null) {
    form.append("expected_people", String(expectedPeople));
  }
  if (referenceMode) {
    form.append("reference_mode", String(referenceMode));
  }

  const data = await postFormData(API_CONFIG.similarityEndpoint, form, {
    signal,
    timeoutMs: API_CONFIG.similarityTimeoutMs,
  });
  return normalizeSimilarityResult(data);
}

export async function checkAiHealth() {
  try {
    const res = await fetch(resolveUrl(API_CONFIG.healthEndpoint), { cache: "no-store" });
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

/**
 * Stage 0: Validate individual uploaded image.
 */
export async function validateSingleImage({ image, kind, peopleCount, signal }) {
  const blob = await imageSourceToBlob(image);
  const form = new FormData();
  form.append("image", blob, "upload.jpg");
  form.append("kind", kind);
  if (kind === "group") form.append("people_count", String(peopleCount));

  return await postFormData(API_CONFIG.validateEndpoint, form, {
    signal,
    timeoutMs: 60_000,
  });
}

/**
 * Extract 17-keypoint COCO skeleton(s) via backend CPU YOLO11n-pose.
 */
export async function extractPoseSkeleton({
  image,
  peopleCount,
  signal,
  timeoutMs = 15_000,
}) {
  const blob = await imageSourceToBlob(image);
  const form = new FormData();
  form.append("image", blob, "frame.jpg");
  if (peopleCount != null) form.append("people_count", String(peopleCount));

  return await postFormData(API_CONFIG.poseSkeletonEndpoint, form, {
    signal,
    timeoutMs,
  });
}

/**
 * Validate live skeleton against reference skeleton via System-1 model.
 */
export async function validatePoseSkeleton({
  referenceSkeleton,
  liveSkeleton,
  peopleCount,
  signal,
  timeoutMs = 30_000,
}) {
  const form = new FormData();
  form.append("reference_skeleton_json", JSON.stringify(referenceSkeleton));
  form.append("live_skeleton_json", JSON.stringify(liveSkeleton));
  if (peopleCount != null) form.append("people_count", String(peopleCount));

  return await postFormData(API_CONFIG.validateSkeletonEndpoint, form, {
    signal,
    timeoutMs,
  });
}
