/** Pose-specific retake coaching: combines AI Stage-3 similarity scores with rule-based tips. */
import { currentPose, state } from "../state.js";

const VARIANT_TIPS = [
  "Đặt trọng tâm lên một chân và xoay vai nhẹ để dáng đứng tự nhiên hơn.",
  "Nghiêng người vừa phải, giữ lưng thẳng và không che mặt người bên cạnh.",
  "Đưa tay có chủ đích, tránh để hai cánh tay che toàn bộ phần thân.",
  "Thử lệch góc người 20–30° so với camera để ảnh có chiều sâu.",
  "Tách nhẹ hai chân và thả lỏng vai, tránh đứng quá cứng.",
  "Cử động nhỏ giữa các lần bấm chụp để tìm khoảnh khắc tự nhiên.",
];
const STYLE_TIP = {
  Casual: "Casual: mỉm cười tự nhiên, thả lỏng tay và hạn chế gồng vai.",
  Fashion:
    "Fashion: giữ cổ dài, mắt hướng chủ động và tạo đường chéo bằng tay/chân.",
  JoJo: "JoJo: nhấn mạnh đường nét tay, góc vai và biểu cảm mạnh, nhưng giữ thăng bằng.",
};

/** Generates actionable retake tips from Stage 3 System-1 similarity breakdown. */
export function buildSimilarityCoaching(similarityResult) {
  const pose = currentPose();
  const title = pose ? `Gợi ý điều chỉnh cho “${pose.title}”` : "Gợi ý điều chỉnh tư thế";
  const b = similarityResult?.breakdown || {};
  const gateReason = similarityResult?.gate_reason;
  const tips = [];

  if (similarityResult?.has_person === false || gateReason === "no_person_detected") {
    tips.push("Không phát hiện thấy người trong ảnh chụp — hãy đứng vào khung hình và chụp lại.");
    if (state.aiAnalysis?.placement_hint) {
      tips.push(`Vị trí đề xuất trong bối cảnh: ${state.aiAnalysis.placement_hint}.`);
    }
    return { title, tips };
  }

  if (similarityResult?.subject_count_match === false || gateReason === "subject_count_mismatch") {
    const expected = state.people || 1;
    tips.push(
      `Số lượng người trong ảnh chụp chưa khớp với ảnh mẫu (cần ${expected} người) — hãy kiểm tra đủ mọi người trong khung hình rồi chụp lại.`,
    );
    if (state.aiAnalysis?.placement_hint) {
      tips.push(`Vị trí đề xuất trong bối cảnh: ${state.aiAnalysis.placement_hint}.`);
    }
    return { title, tips };
  }

  if (gateReason === "pose_below_minimum") {
    tips.push(
      `Bố cục và bối cảnh đã khá khớp, nhưng tư thế tay chân mới đạt ${b.pose_alignment ?? 0}% (cần tối thiểu 70%) — hãy chỉnh lại dáng đứng, vai và vị trí đặt tay theo mẫu.`,
    );
  } else if (typeof b.pose_alignment === "number" && b.pose_alignment < 75) {
    tips.push(
      `Tư thế cơ thể & tay chân đang đạt ${b.pose_alignment}% — hãy đối chiếu kỹ hướng nghiêng đầu, vai và vị trí đặt tay trong pose mẫu.`,
    );
  }
  if (typeof b.framing_and_angle === "number" && b.framing_and_angle < 75) {
    tips.push(
      `Góc máy & bố cục đạt ${b.framing_and_angle}% — thử điều chỉnh khoảng cách đứng hoặc độ cao camera cho khớp khung hình mẫu.`,
    );
  }
  if (typeof b.scene_and_background === "number" && b.scene_and_background < 75) {
    tips.push(
      `Tương tác bối cảnh & ánh sáng đạt ${b.scene_and_background}% — căn lại vị trí đứng/ngồi so với vật thể nền và hướng sáng.`,
    );
  }
  if (!tips.length) {
    if (similarityResult?.passed === false) {
      tips.push(
        `Điểm tương đồng đang đạt ${similarityResult?.similarity_score ?? 0}% (cần từ ${similarityResult?.threshold ?? 78}%) — hãy tinh chỉnh thêm tư thế và góc máy để sát ảnh mẫu hơn.`,
      );
    } else {
      tips.push(
        `Tư thế và bố cục đã khớp rất tốt (${similarityResult?.similarity_score ?? 0}%)! Bạn có thể lưu ngay hoặc thử biểu cảm tự nhiên hơn.`,
      );
    }
  }
  if (state.aiAnalysis?.placement_hint) {
    tips.push(`Vị trí đề xuất trong bối cảnh: ${state.aiAnalysis.placement_hint}.`);
  }
  return { title, tips };
}

/** @returns {{title:string, tips:string[]}} Short guidance for the current pose. */
export function retakeCoaching() {
  if (state.similarityResult) {
    return buildSimilarityCoaching(state.similarityResult);
  }
  const pose = currentPose();
  if (!pose)
    return {
      title: "Điều chỉnh tư thế",
      tips: ["Đứng trong khung hình trước khi bấm chụp."],
    };
  const variantIdx = Number.isFinite(pose.variant) ? pose.variant : 0;
  const countTip =
    state.people === 1
      ? "Giữ đủ đầu và bàn chân trong khung, chừa một ít khoảng trống phía trên."
      : `Căn đủ cả ${state.people} người trong khung; đứng so le để không che nhau và kiểm tra chân/tay mọi người.`;
  return {
    title: `Chỉnh lại pose “${pose.title}”`,
    tips: [
      VARIANT_TIPS[variantIdx % VARIANT_TIPS.length],
      countTip,
      STYLE_TIP[state.style] || STYLE_TIP.Casual,
      "Ánh sáng nên hướng vào mặt, kiểm tra nền phía sau và giữ máy ổn định.",
    ],
  };
}
