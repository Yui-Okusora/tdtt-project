/**
 * POSEXIMI - AI VALIDATION & DEMO FALLBACK
 * Now integrates directly with Stage 0 (upload validation) System-1 AI to evaluate photos immediately.
 */
import { state } from "../state.js";
import { iconMarkup } from "../icons.js";

export const DEMO_SCENARIOS = Object.freeze([
  { id: "technical", label: "Chế độ thường", short: "Kiểm tra bằng AI thật" },
  { id: "both-valid", label: "Cả hai hợp lệ", short: "2 ảnh đạt" },
  { id: "both-invalid", label: "Cả hai lỗi", short: "2 ảnh lỗi" },
  { id: "background-invalid", label: "Nền lỗi", short: "Nền lỗi · Nhóm đạt" },
  { id: "group-invalid", label: "Ảnh nhóm lỗi", short: "Nền đạt · Nhóm lỗi" },
]);

export function evaluateDemoPhoto(
  kind,
  scenario,
  hasPhoto,
  people = 2,
  technicalChecked = false,
) {
  if (!hasPhoto) {
    return {
      status: "empty",
      title: "Chưa có ảnh",
      detail: "Tải ảnh lên để tiếp tục",
      instruction: "",
    };
  }

  // --- Real AI Validation Integration (Per-image Stage 0) ---
  if (scenario === "technical") {
    if (state.isUploading[kind]) {
      return {
        status: "loading",
        title: "AI đang phân tích...",
        detail: "System-1 đang chấm điểm ảnh.",
        instruction: ""
      };
    }
    
    if (state.aiValidation[kind]) {
       const aiRes = state.aiValidation[kind];
       if (!aiRes.valid) {
           return {
               status: "invalid",
               title: kind === "background" ? "AI: Background lỗi" : "AI: Ảnh nhóm lỗi",
               detail: aiRes.issues?.[0] || "Ảnh không đạt chuẩn để ghép AI.",
               instruction: kind === "background" ? "Hãy chụp bối cảnh không có người." : "Hãy chụp rõ toàn thân, không bị cản."
           };
       }
       return {
           status: "valid",
           title: kind === "background" ? "AI: Background đạt" : "AI: Ảnh người đạt",
           detail: kind === "background" ? "Ảnh trống và đủ điều kiện ghép." : "Ảnh chủ thể rõ nét và đủ sáng.",
           instruction: ""
       };
    }
  
    if (!technicalChecked) {
      return {
        status: "unchecked",
        title: "Cần tải ảnh thật",
        detail: "Ảnh này thuộc bản demo cũ.",
        instruction: "Vui lòng tải lại ảnh thực tế."
      };
    }
    
    // Initial state before AI is called (or if network failed but image loaded)
    return {
      status: "technical",
      title: "File đạt chuẩn",
      detail: "Sẵn sàng phân tích AI.",
      instruction: ""
    };
  }

  // Demo fallbacks
  const fail = scenario === "both-invalid" || scenario === `${kind}-invalid`;
  if (fail && kind === "background") {
    return {
      status: "invalid",
      title: "Ảnh không hợp lệ",
      detail: "Ảnh background có người trong khung hình.",
      instruction: "Cách sửa: sử dụng ảnh căn phòng hoặc phong cảnh trống.",
    };
  }
  if (fail && kind === "group") {
    return {
      status: "invalid",
      title: "Ảnh không hợp lệ",
      detail: `Ảnh nhóm chưa hiển thị đủ ${people} người.`,
      instruction: "Cách sửa: chụp rõ toàn thân và đủ số người.",
    };
  }
  return kind === "background" ?
      {
        status: "valid",
        title: "Ảnh hợp lệ",
        detail: "Background không có người.",
        instruction: "",
      }
    : {
        status: "valid",
        title: "Ảnh hợp lệ",
        detail: `Ảnh thấy đầy đủ toàn thân ${people} người.`,
        instruction: "",
      };
}

export function areDemoPhotosValid(
  scenario,
  backgroundPhoto,
  groupPhoto,
  people = 2,
  technicalChecks = {},
) {
  const bg = evaluateDemoPhoto(
    "background",
    scenario,
    !!backgroundPhoto,
    people,
    technicalChecks.background,
  ).status;
  const group = evaluateDemoPhoto(
    "group",
    scenario,
    !!groupPhoto,
    people,
    technicalChecks.group,
  ).status;
  // A technical file check is NOT an AI content-validation pass.
  // In real-validation mode, require actual positive results from Stage 0.
  if (scenario === "technical") return bg === "valid" && group === "valid";
  return bg === "valid" && group === "valid";
}
