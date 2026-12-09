/** Pose-specific retake coaching driven by Stage-3 VLM_MODEL output (no hardcoded pose tips). */
import { state } from "../state.js";

/** Returns VLM-generated pose adjustment suggestions for the Similarity result panel. */
export function buildSimilarityCoaching(similarityResult) {
  const modelTitle =
    typeof similarityResult?.coaching_title === "string" &&
    similarityResult.coaching_title.trim()
      ? similarityResult.coaching_title.trim()
      : "Gợi ý điều chỉnh tư thế";
  const modelTips = Array.isArray(similarityResult?.coaching_tips)
    ? similarityResult.coaching_tips
        .map((tip) => String(tip || "").trim())
        .filter(Boolean)
    : [];

  if (modelTips.length > 0) {
    return { title: modelTitle, tips: modelTips };
  }

  const gateReason = similarityResult?.gate_reason;
  const b = similarityResult?.breakdown || {};
  if (similarityResult?.has_person === false || gateReason === "no_person_detected") {
    return {
      title: modelTitle,
      tips: ["Không phát hiện thấy người trong ảnh chụp — hãy đứng vào khung hình và chụp lại."],
    };
  }
  if (similarityResult?.subject_count_match === false || gateReason === "subject_count_mismatch") {
    return {
      title: modelTitle,
      tips: [
        `Số lượng người trong ảnh chụp chưa khớp với ảnh mẫu (cần ${state.people || 1} người).`,
      ],
    };
  }
  if (gateReason === "pose_below_minimum") {
    return {
      title: modelTitle,
      tips: [
        `Tư thế tay chân mới đạt ${b.pose_alignment ?? 0}% (cần tối thiểu 70%). Bấm "Chấm điểm lại bằng AI" để nhận gợi ý điều chỉnh chi tiết từ VLM.`,
      ],
    };
  }

  return {
    title: modelTitle,
    tips: [
      'Chưa nhận được đề xuất tạo dáng chi tiết từ model VLM. Hãy bấm "Chấm điểm lại bằng AI" để thử lại.',
    ],
  };
}

/** @returns {{title:string, tips:string[]}} Guidance for the camera retake banner. */
export function retakeCoaching() {
  if (state.similarityResult) {
    return buildSimilarityCoaching(state.similarityResult);
  }
  return {
    title: "Gợi ý điều chỉnh tư thế",
    tips: ['Hãy bấm "Chấm điểm khớp bằng AI" để model VLM phân tích cách đặt tay chân theo ảnh mẫu.'],
  };
}
