/** Reactive shared client state, NOT a server database or user account. */
import { POSE_PRESETS } from "./data.js";
import { areUploadedPhotosValid } from "./services/input-photo-validation.js";

export const INITIAL_VISIBLE_POSES = 6;
export const LOAD_MORE_POSE_STEP = 3;
export const MAX_POSE_LOAD_MORE_CLICKS = 2;

export const state = {
  user: null,
  page: "home",
  wizardStep: 1,
  poseIndex: 0,
  poseLoadMoreClicks: 0,
  people: 2,
  style: "Casual",
  background: "studio",
  backgroundPhoto: null,
  groupPhoto: null,
  capturedPhoto: null,
  photoTitle: "",
  poseId: null,
  suggestions: [],
  // Live AI Pipeline state (Stage 1 -> Stage 2 -> Stage 3)
  aiValidation: { background: null, group: null },
  isUploading: { background: false, group: false },
  aiValidationError: null,
  aiAnalysis: null,
  aiCandidates: [],
  aiPreviewByPose: {},
  aiPreviewStatusByPose: {},
  aiPreviewErrorByPose: {},
  poseSkeletonByPose: {},
  similarityResult: null,
  similarityLoading: false,
  similarityError: null,
  showAllPoses: false,
  recommendationsReady: false,
  analyzing: false,
  libraryLoading: false,
  albums: [],
  busy: false,
  libraryToken: 0,
  camera: {
    stream: null,
    facing: "user",
    zoom: 1,
    minZoom: 1,
    maxZoom: 3,
    zoomSupported: false,
    digitalZoom: 1,
    showPoseOverlay: true,
    overlayOpacity: 0.95,
    realtimeCheckEnabled: true,
    skeletonLoading: false,
    skeletonPreparing: false,
    grid: false,
    timer: 0,
    capturing: false,
    requesting: false,
  },
  inputCameraKind: null,
  inputCameraFacing: "user",
  inputCameraStream: null,
  fileTarget: "group",
  pendingPreview: null,
  previewImage: null,
  workspaceExpanded: null,
  resultTab: "mine",
  libraryFilter: "all",
  librarySort: "newest",
  librarySearch: "",
  retakeNotes: [],
  retakeTitle: "",
};
export function poseList() {
  if (Array.isArray(state.aiCandidates) && state.aiCandidates.length > 0) {
    return state.aiCandidates;
  }
  const key =
    state.people === 1
      ? "solo"
      : state.people === 2
        ? "duo"
        : state.people === 3
          ? "trio"
          : "group";
  const local = POSE_PRESETS[key].map(([id, title, description, variant]) => ({
    id,
    title,
    description,
    variant,
  }));
  // Validated server response, if available, can override ordering.
  if (!state.suggestions.length) return local;
  const byId = new Map(local.map((p) => [p.id, p]));
  const ordered = state.suggestions.map((id) => byId.get(id)).filter(Boolean);
  return [
    ...ordered,
    ...local.filter((p) => !state.suggestions.includes(p.id)),
  ];
}
export function currentPose() {
  return poseList().find((p) => p.id === state.poseId) || null;
}
export function inputsReady() {
  return areUploadedPhotosValid({
    backgroundPhoto: state.backgroundPhoto,
    groupPhoto: state.groupPhoto,
    validation: state.aiValidation,
    uploading: state.isUploading,
    people: state.people,
  });
}
export function canEnter(page) {
  if (page === "home" || page === "library") return true;
  if (page === "poses") return true;
  if (page === "capture") return Boolean(currentPose());
  if (page === "result") return Boolean(currentPose() && state.capturedPhoto);
  return false;
}
export const pageNames = {
  home: "Trang chủ",
  poses: "Gợi ý tư thế",
  capture: "Chụp ảnh",
  result: "Kết quả",
  library: "Thư viện",
};
