/**
 * PoseXimi PWA application entry point.
 * Sections: Login | Navigation | Upload | AI Pipeline (Stage 1-3) | Camera | Albums | Events.
 */
import {
  state,
  poseList,
  currentPose,
  inputsReady,
  canEnter,
  pageNames,
  INITIAL_VISIBLE_POSES,
  LOAD_MORE_POSE_STEP,
  MAX_POSE_LOAD_MORE_CLICKS,
} from "./state.js";
import { iconMarkup, decorateIcons } from "./icons.js";
import { poseSVG } from "./art.js";
import {
  $,
  safe,
  toast,
  showModal,
  closeModal,
  dateDisplay,
} from "./ui.js";
import { ensureLoadingVideosPlay } from "./components/LoadingIndicators.js";
import { renderHome } from "./views/home.js";
import { renderPoses } from "./views/poses.js";
import { renderCapture } from "./views/capture.js";
import { renderResult } from "./views/result.js";
import { renderLibrary } from "./views/library.js";
import { photoGrid } from "./views/shared.js";
import { readAlbums, storeAlbum, deleteAlbum } from "./services/storage.js";
import { decodeFile } from "./services/images.js";
import {
  openCamera,
  flipCamera,
  setZoom,
  applyVideoZoomTransform,
  stopCamera,
  captureCamera,
  openInputCamera,
  flipInputCamera,
  stopInputCamera,
  attachInputCamera,
  captureInput,
} from "./services/camera.js";
import {
  fetchPoseCandidates,
  previewPose,
  evaluateCaptureSimilarity,
  validateSingleImage,
} from "./services/ai.js";
import {
  startRealtimePoseCheck,
  stopRealtimePoseCheck,
  ensureReferenceSkeleton,
  renderReferenceSkeletonThumb,
} from "./services/pose-realtime.js";
import {
  loginAccount,
  registerAccount,
  currentAccount,
  logoutAccount,
  verifyEmail,
  resendVerification,
  forgotPassword,
  resetPassword,
} from "./services/auth.js";
import {
  retakeCoaching,
  buildSimilarityCoaching,
} from "./services/pose-feedback.js";
import {
  normalizePhotoTitle,
  validatePhotoTitle,
  filenameFromTitle,
} from "./services/photo-title.js";
import {
  saveSessionState,
  loadSessionState,
  clearSessionState,
  syncUrlHash,
  parseUrlHash,
  clearUrlHash,
} from "./services/session-state.js";
import { initAppearance } from "./services/appearance.js";
import { MainLayout } from "./components/MainLayout.js";
import { renderPoseCardInner } from "./components/PoseCarousel.js";
import { PoseDetailModal } from "./components/PoseDetailModal.js";
import { createSignupValidation } from "./services/signup-validation.js";

const main = $("#main"),
  input = $("#photoInput");
const workspace = $("#workspace"),
  bottomNav = $("#mainNav");
const pages = {
  home: renderHome,
  poses: renderPoses,
  capture: renderCapture,
  result: renderResult,
  library: renderLibrary,
};
let uxCountdownTimer = null;
function cancelUXCountdown() {
  if (uxCountdownTimer !== null) {
    clearTimeout(uxCountdownTimer);
    uxCountdownTimer = null;
  }
}

// 1) MainLayout — same three destinations throughout the app.
function render() {
  const navPage = ["capture", "result"].includes(state.page)
    ? "poses"
    : state.page;
  $("#pageLabel").textContent = pageNames[state.page] || "Trang chủ";
  bottomNav.innerHTML = MainLayout({ page: navPage });
  main.innerHTML = (pages[state.page] || renderHome)();
  document.body.classList.toggle("px-in-camera", state.page === "capture");
  decorateIcons(main);
  ensureLoadingVideosPlay(main);
  if (state.page === "capture") {
    const pose = currentPose();
    if (
      pose &&
      !state.camera.skeletonPreparing &&
      state.camera.realtimeCheckEnabled &&
      !state.capturedPhoto &&
      state.poseSkeletonByPose?.[pose.id]
    ) {
      renderReferenceSkeletonThumb(state.poseSkeletonByPose[pose.id]);
    }
    attachLiveCamera();
  } else {
    stopRealtimePoseCheck();
  }
  if (state.page === "poses") initPoseCarousel();
}
function syncRealtimePoseCheck() {
  const pose = currentPose();
  const refImg = pose
    ? state.aiPreviewByPose?.[pose.id] || state.previewImage || pose.previewUrl
    : null;
  if (
    state.page === "capture" &&
    state.camera.stream &&
    !state.capturedPhoto &&
    state.camera.realtimeCheckEnabled &&
    pose &&
    refImg
  ) {
    startRealtimePoseCheck({
      poseId: pose.id,
      previewImage: refImg,
      peopleCount: state.people,
    });
  } else {
    stopRealtimePoseCheck();
  }
}
function attachLiveCamera() {
  const video = $("#liveVideo");
  if (video && state.camera.stream) {
    video.srcObject = state.camera.stream;
    video.play().catch(() => toast("Không phát được video camera."));
    applyVideoZoomTransform();
    syncRealtimePoseCheck();
  } else {
    stopRealtimePoseCheck();
  }
}
/** v12: desktop shows two pages of three poses; mobile swipes six individual cards. */
function posesPerPage() {
  return window.matchMedia("(min-width:851px)").matches ? 3 : 1;
}
function updateCarouselIndicators(index) {
  const track = $("#poseCarouselTrack");
  if (!track) return;
  const cards = [...track.querySelectorAll(".px-carousel-card")],
    per = posesPerPage();
  const active = Math.max(
    0,
    Math.min(cards.length - 1, Math.floor(index / per) * per),
  );
  const prevIndex = state.poseIndex;
  state.poseIndex = active;
  if (state.user && prevIndex !== active) {
    saveSessionState(albumOwner(), state, { syncMedia: false });
  }
  cards.forEach((card, i) =>
    card.classList.toggle("is-featured", i === active),
  );
  main
    .querySelectorAll(".px-carousel-dots button")
    .forEach((button) =>
      button.classList.toggle(
        "is-active",
        Number(button.dataset.index) === active,
      ),
    );
  const page = main.querySelector("#posePageNumber");
  if (page)
    page.textContent = `Trang ${Math.floor(active / per) + 1} / ${Math.max(1, Math.ceil(cards.length / per))}`;
  const prev = main.querySelector('[data-action="carousel-prev"]'),
    next = main.querySelector('[data-action="carousel-next"]');
  if (prev) prev.disabled = active === 0;
  if (next) next.disabled = active >= cards.length - per;
}
function initPoseCarousel() {
  const track = $("#poseCarouselTrack");
  if (!track) return;
  const cards = [...track.querySelectorAll(".px-carousel-card")];
  if (!cards.length) return;
  const per = posesPerPage();
  state.poseIndex = Math.floor((state.poseIndex || 0) / per) * per;
  const go = () => {
    const card = cards[state.poseIndex];
    if (card) track.scrollLeft = card.offsetLeft - cards[0].offsetLeft;
    updateCarouselIndicators(state.poseIndex);
  };
  go();
  const update = () => {
    const scroll = Math.max(0, track.scrollLeft),
      step =
        cards.length > 1
          ? cards[1].offsetLeft - cards[0].offsetLeft
          : track.clientWidth;
    const closest = Math.round(scroll / Math.max(1, step));
    const active = per === 3 ? Math.round(closest / 3) * 3 : closest;
    updateCarouselIndicators(active);
  };
  track.addEventListener("scroll", update, { passive: true });
  track.addEventListener("keydown", (event) => {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      moveCarousel(event.key === "ArrowRight" ? 1 : -1);
    }
  });
}
function moveCarousel(direction = 1, index) {
  const track = $("#poseCarouselTrack");
  if (!track) return;
  const cards = [...track.querySelectorAll(".px-carousel-card")];
  if (!cards.length) return;
  const per = posesPerPage();
  const maxStart = Math.floor((cards.length - 1) / per) * per;
  const target =
    index !== undefined ? Number(index) : state.poseIndex + direction * per;
  const next = Math.min(maxStart, Math.max(0, Math.floor(target / per) * per));
  updateCarouselIndicators(next);
  track.scrollTo({
    left: cards[next].offsetLeft - cards[0].offsetLeft,
    behavior: "smooth",
  });
}
function navigate(page, { pushHistory = true } = {}) {
  if (!canEnter(page)) {
    toast("Hãy chọn một tư thế trước khi mở camera.");
    return;
  }
  if (state.page === "capture" && page !== "capture") {
    cancelUXCountdown();
    stopThinkingTextCycle("skeleton");
    skeletonPrepareController?.abort();
    skeletonPrepareController = null;
    state.camera.skeletonPreparing = false;
    stopRealtimePoseCheck();
    stopCamera();
  }
  state.page = page;
  if (state.user) {
    syncUrlHash(state.page, state.wizardStep, { replace: !pushHistory });
    saveSessionState(albumOwner(), state, { syncMedia: false });
  }
  render();
  if (page === "library") refreshLibrary();
  if (page === "result" && !state.similarityResult && !state.similarityLoading) {
    runCaptureSimilarity();
  }
  window.scrollTo({ top: 0, behavior: "instant" });
}

// 2) Auth: Log in is server verified; Sign up has field-strength/confirmation rules.
function authFeedback(id, message, success = false) {
  const node = $(id);
  node.hidden = !message;
  node.textContent = message;
  node.classList.toggle("success", success);
}
let pendingAuthEmail = "";
function verificationModal(email, message = "Nhập mã 6 chữ số được gửi đến email của bạn.") {
  pendingAuthEmail = email;
  showModal(
    `<h2>Xác nhận email</h2><p>Chúng tôi đã gửi mã đến <strong>${safe(email)}</strong>.</p>
    <form id="verifyEmailForm" class="login-form px-auth-code-form">
      <label for="verifyCode">Mã xác nhận (6 chữ số)</label>
      <input id="verifyCode" name="code" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="6" pattern="[0-9]{6}" placeholder="000000" required />
      <p id="verifyFeedback" class="auth-feedback" role="alert" hidden></p>
      <button class="btn btn-primary btn-large" type="submit">Xác nhận email</button>
    </form>
    <p class="muted">${safe(message)}</p>
    <div class="modal-actionbar"><button class="btn btn-outline" type="button" data-action="resend-verification">Gửi lại mã</button><button class="btn btn-outline" type="button" data-action="modal-close">Đóng</button></div>`,
    "px-auth-modal",
  );
  $("#verifyCode").focus();
}
function forgotPasswordModal() {
  showModal(
    `<h2>Quên mật khẩu?</h2><p>Nhập email đã đăng ký để nhận mã xác nhận.</p>
    <form id="forgotPasswordForm" class="login-form px-auth-code-form">
      <label for="forgotEmail">Email tài khoản</label>
      <input id="forgotEmail" name="email" type="email" autocomplete="email" placeholder="ban@example.com" required />
      <p id="forgotFeedback" class="auth-feedback" role="alert" hidden></p>
      <button class="btn btn-primary btn-large" type="submit">Gửi mã khôi phục</button>
    </form>`,
    "px-auth-modal",
  );
  const loginValue = $("#email").value.trim();
  if (loginValue.includes("@")) $("#forgotEmail").value = loginValue;
  $("#forgotEmail").focus();
}
function resetPasswordModal(email, note = "") {
  pendingAuthEmail = email;
  showModal(
    `<h2>Đặt lại mật khẩu</h2><p>Nếu <strong>${safe(email)}</strong> đã được xác nhận, bạn sẽ nhận mã qua mail.</p>
    <form id="resetPasswordForm" class="login-form px-auth-code-form">
      <label for="resetCode">Mã từ email</label><input id="resetCode" type="text" inputmode="numeric" autocomplete="one-time-code" maxlength="6" pattern="[0-9]{6}" placeholder="000000" required />
      <label for="resetNewPassword">Mật khẩu mới</label><input id="resetNewPassword" type="password" autocomplete="new-password" minlength="8" placeholder="Ít nhất 8 ký tự, có chữ in hoa" required />
      <label for="resetConfirmPassword">Nhập lại mật khẩu</label><input id="resetConfirmPassword" type="password" autocomplete="new-password" required />
      <p id="resetFeedback" class="auth-feedback" role="alert" hidden></p>
      <button class="btn btn-primary btn-large" type="submit">Đổi mật khẩu</button>
    </form><p class="muted">${safe(note)}</p>
    <div class="modal-actionbar"><button class="btn btn-outline" type="button" data-action="resend-reset">Gửi lại mã</button><button class="btn btn-outline" type="button" data-action="modal-close">Hủy</button></div>`,
    "px-auth-modal",
  );
  $("#resetCode").focus();
}
function showAuthView(view) {
  $("#loginView").hidden = view !== "login";
  $("#signupView").hidden = view !== "signup";
  $("#workspace").hidden = true;
  authFeedback("#loginFeedback", "");
  authFeedback("#signupFeedback", "");
  (view === "signup" ? $("#signupUsername") : $("#email")).focus();
}
const signupValidator = createSignupValidation();
/** Local album namespace for each account / browser-guest session. */
function albumOwner() { return state.user?.id || "guest"; }
function persistSession({ syncMedia = false, replaceHash = true } = {}) {
  if (!state.user) return;
  syncUrlHash(state.page, state.wizardStep, { replace: replaceHash });
  saveSessionState(albumOwner(), state, { syncMedia });
}
async function enterStudio(user, { restore = false } = {}) {
  if (user.guest && !user.id) user.id = crypto.randomUUID();
  state.user = user;
  if (user.guest)
    sessionStorage.setItem("poseximi-v31-guest", JSON.stringify(user));
  else sessionStorage.removeItem("poseximi-v31-guest");
  $("#loginView").hidden = true;
  $("#signupView").hidden = true;
  $("#workspace").hidden = false;
  const name = user.name || "Khách";
  $("#profileName").textContent = name;
  $("#avatar").textContent = name.slice(0, 1).toUpperCase();

  if (restore) {
    const owner = albumOwner();
    const hashRoute = parseUrlHash();
    const saved = await loadSessionState(owner);
    if (!state.user || albumOwner() !== owner) return;
    if (saved) {
      if (saved.people) state.people = Number(saved.people) || 2;
      if (saved.style) state.style = saved.style;
      if (saved.background) state.background = saved.background;
      if ("backgroundPhoto" in saved) state.backgroundPhoto = saved.backgroundPhoto || null;
      if ("groupPhoto" in saved) state.groupPhoto = saved.groupPhoto || null;
      if ("capturedPhoto" in saved) state.capturedPhoto = saved.capturedPhoto || null;
      if ("previewImage" in saved) state.previewImage = saved.previewImage || null;
      if (Array.isArray(saved.aiCandidates)) state.aiCandidates = saved.aiCandidates;
      if (saved.aiPreviewByPose && typeof saved.aiPreviewByPose === "object") {
        state.aiPreviewByPose = saved.aiPreviewByPose;
      }
      if (saved.aiPreviewStatusByPose && typeof saved.aiPreviewStatusByPose === "object") {
        state.aiPreviewStatusByPose = saved.aiPreviewStatusByPose;
      }
      if (saved.poseSkeletonByPose && typeof saved.poseSkeletonByPose === "object") {
        state.poseSkeletonByPose = saved.poseSkeletonByPose;
      }
      if ("poseId" in saved) state.poseId = saved.poseId || null;
      if (typeof saved.poseIndex === "number") state.poseIndex = saved.poseIndex;
      if (typeof saved.poseLoadMoreClicks === "number") {
        state.poseLoadMoreClicks = Math.min(
          MAX_POSE_LOAD_MORE_CLICKS,
          Math.max(0, saved.poseLoadMoreClicks),
        );
      }
      if (typeof saved.recommendationsReady === "boolean") {
        state.recommendationsReady = saved.recommendationsReady;
      }
      if (Array.isArray(saved.suggestions)) state.suggestions = saved.suggestions;
      if ("aiAnalysis" in saved) state.aiAnalysis = saved.aiAnalysis || null;
      if (saved.aiValidation && typeof saved.aiValidation === "object") {
        state.aiValidation = {
          background: saved.aiValidation.background || null,
          group: saved.aiValidation.group || null,
        };
      }
      if (typeof saved.photoTitle === "string") state.photoTitle = saved.photoTitle;
      if (saved.resultTab) state.resultTab = saved.resultTab === "sample" ? "sample" : "mine";
      if (saved.libraryFilter) state.libraryFilter = saved.libraryFilter;
      if (saved.librarySort) state.librarySort = saved.librarySort;
      if (typeof saved.librarySearch === "string") state.librarySearch = saved.librarySearch;
      if ("similarityResult" in saved) state.similarityResult = saved.similarityResult || null;
      if (Array.isArray(saved.retakeNotes)) state.retakeNotes = saved.retakeNotes;
      if (typeof saved.retakeTitle === "string") state.retakeTitle = saved.retakeTitle;
    }

    const desiredStep =
      hashRoute?.page === "home" && hashRoute.wizardStep
        ? hashRoute.wizardStep
        : saved?.wizardStep || 1;
    state.wizardStep = Math.min(3, Math.max(1, Number(desiredStep) || 1));

    let targetPage = hashRoute?.page || saved?.page || "home";
    if (targetPage === "result" && !canEnter("result")) {
      targetPage = canEnter("capture")
        ? "capture"
        : state.recommendationsReady && inputsReady()
          ? "poses"
          : "home";
    } else if (targetPage === "capture" && !canEnter("capture")) {
      targetPage = state.recommendationsReady && inputsReady() ? "poses" : "home";
    } else if (!canEnter(targetPage)) {
      targetPage = "home";
    }
    navigate(targetPage, { pushHistory: false });
    return;
  }

  state.wizardStep = 1;
  navigate("home", { pushHistory: false });
}
async function logout() {
  suggestionsController?.abort();
  suggestionsController = null;
  previewQueuePromise = null;
  state.analyzing = false;
  stopRealtimePoseCheck();
  stopCamera();
  stopInputCamera();
  const prevOwner = albumOwner();
  if (state.user && !state.user.guest) {
    try {
      await logoutAccount();
    } catch (e) {
      console.error("Logout API:", e.message);
      toast("Không thể đăng xuất khỏi máy chủ. Vui lòng kiểm tra kết nối và thử lại.");
      return; // Do not claim to be logged out while the server cookie remains valid.
    }
  }
  state.user = null;
  state.capturedPhoto = null;
  state.backgroundPhoto = null;
  state.groupPhoto = null;
  resetRecommendations({ clearValidation: true });
  state.albums = [];
  state.wizardStep = 1;
  sessionStorage.removeItem("poseximi-v31-guest");
  await clearSessionState(prevOwner);
  clearUrlHash();
  $("#loginForm").reset();
  $("#signupForm").reset();
  showAuthView("login");
}
async function submitLogin(event) {
  event.preventDefault();
  const username = $("#email").value.trim(),
    password = $("#password").value;
  if (!username || !password) {
    authFeedback("#loginFeedback", "Hãy nhập tên đăng nhập và mật khẩu.");
    return;
  }
  const button = $('#loginForm button[type="submit"]');
  button.disabled = true;
  authFeedback("#loginFeedback", "");
  try {
    const response = await loginAccount({ username, password });
    $("#password").value = "";
    enterStudio({ id: response.user.id, name: response.user.username, email: response.user.email });
  } catch (error) {
    authFeedback("#loginFeedback", error.message);
    if (error.code === "EMAIL_NOT_VERIFIED" && error.email)
      verificationModal(error.email);
  } finally {
    button.disabled = false;
  }
}
async function submitSignup(event) {
  event.preventDefault();
  authFeedback("#signupFeedback", "");
  if (!signupValidator.validateAll()) return;
  const button = $("#signupSubmit");
  button.disabled = true;
  button.textContent = "Đang tạo tài khoản…";
  try {
    const username = $("#signupUsername").value.trim(),
      email = $("#signupEmail").value.trim();
    const result = await registerAccount({
      username,
      email,
      password: $("#signupPassword").value,
    });
    $("#signupForm").reset();
    signupValidator.reset();
    showAuthView("login");
    $("#email").value = username;
    verificationModal(result.email || email);
  } catch (error) {
    if (error.code === "EMAIL_DELIVERY_FAILED") {
      showAuthView("login");
      verificationModal(error.email, error.message);
    } else authFeedback("#signupFeedback", error.message);
  } finally {
    button.disabled = false;
    button.textContent = "Tạo tài khoản ↗";
  }
}

// 3) Home: reconfigure state, invalidate obsolete pose selections and AI results.
const inputValidationControllers = { background: null, group: null };
function invalidateInputValidation(kind) {
  inputValidationControllers[kind]?.abort();
  inputValidationControllers[kind] = null;
  state.aiValidation[kind] = null;
  state.isUploading[kind] = false;
}
function resetRecommendations({ clearValidation = false } = {}) {
  suggestionsController?.abort();
  suggestionsController = null;
  previewQueuePromise = null;
  state.analyzing = false;
  stopRealtimePoseCheck();
  state.poseIndex = 0;
  state.poseLoadMoreClicks = 0;
  state.recommendationsReady = false;
  state.suggestions = [];
  if (clearValidation) {
    invalidateInputValidation("background");
    invalidateInputValidation("group");
  }
  state.aiValidationError = null;
  state.aiAnalysis = null;
  state.aiCandidates = [];
  state.aiPreviewByPose = {};
  state.aiPreviewStatusByPose = {};
  state.aiPreviewErrorByPose = {};
  state.poseSkeletonByPose = {};
  state.previewImage = null;
  state.similarityResult = null;
  state.similarityLoading = false;
  state.similarityError = null;
  state.poseId = null;
  state.capturedPhoto = null;
  state.photoTitle = "";
  state.showAllPoses = false;
  state.retakeNotes = [];
  state.retakeTitle = "";
}
/** Fail closed and prevent slow responses from older uploads from overwriting new photo results. */
async function validateInputPhoto(kind, imageData) {
  invalidateInputValidation(kind);
  const controller = new AbortController();
  inputValidationControllers[kind] = controller;
  const selectedPeople = state.people;
  state.isUploading[kind] = true;
  render();
  try {
    const result = await validateSingleImage({
      image: imageData, kind,
      peopleCount: kind === "group" ? selectedPeople : undefined,
      signal: controller.signal,
    });
    if (!result || typeof result.valid !== "boolean") throw new Error("AI không trả kết quả kiểm tra hợp lệ.");
    if (inputValidationControllers[kind] !== controller ||
        (kind === "background" ? state.backgroundPhoto : state.groupPhoto) !== imageData ||
        (kind === "group" && selectedPeople !== state.people)) return;
    state.aiValidation[kind] = {
      ...result, validatedPeopleCount: kind === "group" ? selectedPeople : undefined,
    };
  } catch (error) {
    if (inputValidationControllers[kind] !== controller) return;
    state.aiValidation[kind] = { valid: false, serviceError: true, issues: [error.message || "AI không sẵn sàng. Hãy thử lại."] };
  } finally {
    if (inputValidationControllers[kind] === controller) {
      inputValidationControllers[kind] = null;
      state.isUploading[kind] = false;
      persistSession({ syncMedia: true });
      render();
    }
  }
}
function setConfig(kind, value) {
  if (kind === "people") {
    const count = Number(value);
    if (count !== state.people) {
      state.people = count;
      invalidateInputValidation("group");
      resetRecommendations();
      if (state.groupPhoto) void validateInputPhoto("group", state.groupPhoto);
    }
  } else if (kind === "style" && state.style !== value) {
    state.style = value;
    resetRecommendations(); // Style does not change image validity.
  }
  persistSession({ syncMedia: false });
  render();
}
function beginUpload(kind) {
  state.fileTarget = kind;
  input.value = "";
  input.click();
}
/** @param {File|undefined} file - Browser-selected or drag-and-dropped image. */
async function processFile(file) {
  if (!file) return;
  const target = state.fileTarget;
  try {
    const result = await decodeFile(file); // Format, file size and pixel-resolution checks.
    if (target === "background" || target === "group") {
      invalidateInputValidation(target);
      if (target === "background") state.backgroundPhoto = result.dataUrl;
      else state.groupPhoto = result.dataUrl;
      resetRecommendations();
      persistSession({ syncMedia: true });
      await validateInputPhoto(target, result.dataUrl);
    } else if (target === "capture" && state.page === "capture") {
      state.capturedPhoto = result.dataUrl;
      state.photoTitle = "";
      state.retakeNotes = [];
      state.retakeTitle = "";
      state.similarityResult = null;
      state.similarityError = null;
      stopRealtimePoseCheck();
      stopCamera();
      persistSession({ syncMedia: true });
      runCaptureSimilarity();
    } else return;
    render();
    if (target === "capture") toast("Đã thêm ảnh thành công.");
  } catch (error) {
    toast(error.message || "Không đọc được ảnh.");
  }
}
async function launchInputCamera(kind) {
  const initialFacing = kind === "background" ? "environment" : "user";
  showModal(
    `<h2>Chụp ${kind === "background" ? "ảnh background" : "ảnh toàn thân mọi người"}</h2><div class="modal-camera-stage ${initialFacing === "user" ? "is-selfie" : ""}"><video id="inputLiveVideo" autoplay muted playsinline></video></div><p class="capture-footnote">Giữ thiết bị ổn định, lấy đủ khung hình.</p><div class="modal-actionbar"><button class="btn btn-outline" type="button" data-action="modal-close">Hủy</button><button class="btn btn-outline" type="button" id="flipInputCameraBtn" data-action="flip-input-camera">${initialFacing === "user" ? "Đổi sang cam sau" : "Đổi sang cam trước"}</button><button class="btn btn-primary" type="button" data-action="take-input-photo">Chụp ảnh</button></div>`,
    "camera-input-modal",
  );
  try {
    await openInputCamera(kind, initialFacing);
    attachInputCamera();
  } catch (error) {
    stopInputCamera();
    closeModal();
    toast(error.message || "Không thể mở camera.");
  }
}
async function takeInputPhoto() {
  try {
    const kind = state.inputCameraKind;
    const image = captureInput();
    if (kind !== "background" && kind !== "group") return;
    invalidateInputValidation(kind);
    if (kind === "background") state.backgroundPhoto = image.dataUrl;
    else state.groupPhoto = image.dataUrl;
    stopInputCamera();
    closeModal();
    resetRecommendations();
    persistSession({ syncMedia: true });
    render();
    await validateInputPhoto(kind, image.dataUrl);
  } catch (error) {
    toast(error.message || "Không thể chụp ảnh đầu vào.");
  }
}

// 4) Stage 1: AI Quality Gate (System-1) -> VLM Scene/Subject Analysis -> RAG Pose Candidates
function formatCandidateTitle(cand, index) {
  const meta = cand.metadata || {};
  const tags = Array.isArray(meta.tags) ? meta.tags.filter(Boolean) : [];
  if (tags.length) {
    const label = tags.slice(0, 2).join(" · ");
    return label.charAt(0).toUpperCase() + label.slice(1);
  }
  const shot = meta.shot ? String(meta.shot).replace(/_/g, " ") : "";
  if (shot) {
    return `Pose ${index + 1}: ${shot.charAt(0).toUpperCase() + shot.slice(1)}`;
  }
  const stem = String(cand.filename || `Pose ${index + 1}`)
    .replace(/\.[^.]+$/, "")
    .replace(/[_-]+/g, " ");
  return stem.charAt(0).toUpperCase() + stem.slice(1);
}

function formatCandidateDescription(cand, analysis) {
  const meta = cand.metadata || {};
  const parts = [];
  if (meta.group_prompt) parts.push(meta.group_prompt);
  if (Array.isArray(meta.poses) && meta.poses.length) {
    parts.push(meta.poses.join(" "));
  }
  if (!parts.length && analysis?.placement_hint) {
    parts.push(`Gợi ý bố cục: ${analysis.placement_hint}.`);
  }
  return (
    parts.join(" ").trim() ||
    "Tư thế được AI đề xuất phù hợp với bối cảnh và trang phục của bạn."
  );
}

const STAGE1_THINKING_MESSAGES = [
  "Đang đọc bố cục & ánh sáng ảnh nền…",
  "Đang nhận diện số người & trang phục…",
  "Đang tìm kiếm pose tương thích trong kho mẫu…",
  "Đang ghép ảnh xem trước đầu tiên cho bạn…",
];
const thinkingTimers = new Map();

function stopThinkingTextCycle(key) {
  const timer = thinkingTimers.get(key);
  if (timer) {
    clearInterval(timer);
    thinkingTimers.delete(key);
  }
}

function startThinkingTextCycle(key, selector, messages) {
  stopThinkingTextCycle(key);
  if (!Array.isArray(messages) || !messages.length) return;
  let idx = 0;
  const applyText = () => {
    const el = document.querySelector(selector);
    if (!el) return;
    el.textContent = messages[idx % messages.length];
    el.classList.remove("is-swapping");
    void el.offsetWidth;
    el.classList.add("is-swapping");
  };
  applyText();
  const timer = setInterval(() => {
    idx += 1;
    applyText();
  }, 2600);
  thinkingTimers.set(key, timer);
}

let suggestionsController = null;
let previewQueuePromise = null;

function visiblePoseLimit() {
  const clicks = Math.min(
    MAX_POSE_LOAD_MORE_CLICKS,
    Math.max(0, Number(state.poseLoadMoreClicks) || 0),
  );
  return Math.min(
    state.aiCandidates.length,
    INITIAL_VISIBLE_POSES + clicks * LOAD_MORE_POSE_STEP,
  );
}

function updatePoseCardInPlace(poseId, index) {
  if (state.page !== "poses") return;
  const escapedId =
    typeof CSS !== "undefined" && typeof CSS.escape === "function"
      ? CSS.escape(poseId)
      : String(poseId).replace(/"/g, '\\"');
  const card = document.querySelector(`.px-carousel-card[data-pose-id="${escapedId}"]`);
  const pose = state.aiCandidates[index];
  if (!card || !pose) return;
  card.innerHTML = renderPoseCardInner(pose, index);
  decorateIcons(card);
}

function ensureSequentialPreviewQueue(ctrl) {
  if (previewQueuePromise) return previewQueuePromise;
  let currentPromise;
  currentPromise = (async () => {
    try {
      while (suggestionsController === ctrl && !ctrl.signal.aborted) {
        const limit = visiblePoseLimit();
        let nextIdx = -1;
        for (let i = 0; i < limit; i++) {
          const cand = state.aiCandidates[i];
          if (!cand) continue;
          const status = state.aiPreviewStatusByPose[cand.id];
          if (!state.aiPreviewByPose[cand.id] && status !== "error") {
            nextIdx = i;
            break;
          }
        }
        if (nextIdx === -1) break;

        const cand = state.aiCandidates[nextIdx];
        state.aiPreviewStatusByPose[cand.id] = "loading";
        if (!state.analyzing && state.page === "poses") {
          updatePoseCardInPlace(cand.id, nextIdx);
        } else if (state.analyzing) {
          const thinkingEl = document.querySelector("#poseThinkingText");
          if (thinkingEl) {
            thinkingEl.textContent = `Đang ghép ảnh xem trước ${nextIdx + 1}/${limit}…`;
          }
        }

        try {
          const previewRes = await previewPose({
            poseId: cand.id,
            selectedPoseFilename: cand.filename || cand.id,
            people: state.people,
            style: state.style,
            backgroundImage: state.backgroundPhoto,
            peopleImage: state.groupPhoto,
            analysis: state.aiAnalysis,
            signal: ctrl.signal,
          });
          if (suggestionsController !== ctrl || ctrl.signal.aborted) return;

          state.aiPreviewByPose = {
            ...state.aiPreviewByPose,
            [cand.id]: previewRes.imageUrl,
          };
          state.aiPreviewStatusByPose[cand.id] = "done";
          delete state.aiPreviewErrorByPose[cand.id];

          if (state.analyzing) {
            stopThinkingTextCycle("stage1");
            state.analyzing = false;
            persistSession({ syncMedia: true });
            if (state.page === "poses") render();
          } else {
            persistSession({ syncMedia: true });
            if (state.page === "poses") updatePoseCardInPlace(cand.id, nextIdx);
          }
        } catch (error) {
          if (
            suggestionsController !== ctrl ||
            error.name === "AbortError" ||
            ctrl.signal.aborted
          ) {
            return;
          }
          console.warn(`Stage 2 sequential preview failed for ${cand.id}:`, error);
          state.aiPreviewStatusByPose[cand.id] = "error";
          state.aiPreviewErrorByPose[cand.id] =
            error.message || "Không tạo được ảnh xem trước.";
          if (!state.analyzing && state.page === "poses") {
            updatePoseCardInPlace(cand.id, nextIdx);
          }
        }
      }

      if (suggestionsController === ctrl && !ctrl.signal.aborted && state.analyzing) {
        stopThinkingTextCycle("stage1");
        state.analyzing = false;
        persistSession({ syncMedia: true });
        if (state.page === "poses") render();
        toast("Không tạo được ảnh preview nào. Vui lòng thử lại.");
      }
    } finally {
      if (previewQueuePromise === currentPromise) {
        previewQueuePromise = null;
      }
    }
  })();
  previewQueuePromise = currentPromise;
  return currentPromise;
}

function cancelSuggestions() {
  stopThinkingTextCycle("stage1");
  suggestionsController?.abort();
  suggestionsController = null;
  previewQueuePromise = null;
  state.analyzing = false;
  state.recommendationsReady = false;
  state.wizardStep = 3;
  navigate("home");
}

async function requestSuggestions() {
  if (!inputsReady()) {
    const missing = state.backgroundPhoto ? "group" : "background";
    toast(
      !state.backgroundPhoto || !state.groupPhoto
        ? "Vui lòng tải đủ ảnh background và ảnh nhóm."
        : "Có ảnh chưa hợp lệ. Hãy xem hướng dẫn sửa ở bước Ảnh đầu vào.",
    );
    document
      .querySelector(`[data-kind="${missing}"]`)
      ?.closest(".settings-card")
      ?.scrollIntoView({ behavior: "smooth", block: "center" });
    return;
  }
  suggestionsController?.abort();
  previewQueuePromise = null;
  const ctrl = new AbortController();
  suggestionsController = ctrl;
  state.analyzing = true;
  state.poseIndex = 0;
  state.poseLoadMoreClicks = 0;
  state.aiValidationError = null;
  state.aiCandidates = [];
  state.aiPreviewByPose = {};
  state.aiPreviewStatusByPose = {};
  state.aiPreviewErrorByPose = {};
  state.poseSkeletonByPose = {};
  state.previewImage = null;
  state.recommendationsReady = true;
  navigate("poses");
  startThinkingTextCycle("stage1", "#poseThinkingText", STAGE1_THINKING_MESSAGES);

  try {
    const res = await fetchPoseCandidates({
      backgroundImage: state.backgroundPhoto,
      peopleImage: state.groupPhoto,
      people: state.people,
      style: state.style,
      topK: 12,
      includePoseImages: false,
      signal: ctrl.signal,
    });
    if (suggestionsController !== ctrl || ctrl.signal.aborted) return;

    state.aiAnalysis = res.analysis || null;
    const rawCandidates = Array.isArray(res.candidate_poses)
      ? res.candidate_poses
      : [];
    state.aiCandidates = rawCandidates.map((cand, idx) => ({
      id: cand.filename,
      filename: cand.filename,
      title: formatCandidateTitle(cand, idx),
      description: formatCandidateDescription(cand, res.analysis),
      previewUrl: null,
      relevanceScore: cand.relevance_score,
      metadata: cand.metadata || {},
      variant: idx % 6,
    }));
    state.suggestions = state.aiCandidates.map((c) => c.id);
    for (const cand of state.aiCandidates) {
      state.aiPreviewStatusByPose[cand.id] = "pending";
    }

    if (!state.aiCandidates.length) {
      stopThinkingTextCycle("stage1");
      state.analyzing = false;
      persistSession({ syncMedia: true });
      render();
      toast("Không tìm thấy pose phù hợp từ AI, đang dùng bộ mẫu cục bộ.");
      return;
    }

    persistSession({ syncMedia: false });
    await ensureSequentialPreviewQueue(ctrl);
  } catch (error) {
    if (suggestionsController !== ctrl || error.name === "AbortError" || ctrl.signal.aborted) {
      return;
    }
    console.warn("Stage 1 AI pose candidates unavailable, using local presets:", error);
    stopThinkingTextCycle("stage1");
    suggestionsController = null;
    state.analyzing = false;
    state.aiCandidates = [];
    state.suggestions = [];
    persistSession({ syncMedia: true });
    render();
    toast("AI backend chưa sẵn sàng, đang hiển thị bộ pose mẫu cục bộ.");
  }
}

// 5) Offline-first pose detail
function showLocalPoseExample(id) {
  const detail = PoseDetailModal(id);
  if (detail) showModal(detail, "v9-pose-modal");
}

const SKELETON_THINKING_MESSAGES = [
  "Đang nhận diện tư thế từ ảnh xem trước…",
  "Đang trích xuất khung xương chuẩn bằng YOLO…",
  "Đang chuẩn bị khung xương mẫu trước khi vào camera…",
];
let skeletonPrepareController = null;

function cancelSkeletonPrepare() {
  stopThinkingTextCycle("skeleton");
  skeletonPrepareController?.abort();
  skeletonPrepareController = null;
  state.camera.skeletonPreparing = false;
  navigate("poses");
}

async function selectPose(id) {
  const pose = poseList().find((p) => p.id === id);
  if (!pose) return;
  closeModal();
  stopThinkingTextCycle("skeleton");
  skeletonPrepareController?.abort();
  skeletonPrepareController = null;

  state.poseId = id;
  state.previewImage = state.aiPreviewByPose?.[id] || pose.previewUrl || null;
  state.capturedPhoto = null;
  state.photoTitle = "";
  state.similarityResult = null;
  state.similarityError = null;
  state.camera.showPoseOverlay = true;
  state.retakeNotes = [];
  state.retakeTitle = "";

  const needsSkeleton =
    state.camera.realtimeCheckEnabled &&
    Boolean(state.previewImage) &&
    !state.poseSkeletonByPose?.[id];

  if (!needsSkeleton) {
    state.camera.skeletonPreparing = false;
    persistSession({ syncMedia: true });
    navigate("capture");
    return;
  }

  const ctrl = new AbortController();
  skeletonPrepareController = ctrl;
  state.camera.skeletonPreparing = true;
  persistSession({ syncMedia: true });
  navigate("capture");
  startThinkingTextCycle("skeleton", "#skeletonThinkingText", SKELETON_THINKING_MESSAGES);

  try {
    await ensureReferenceSkeleton(id, state.previewImage, state.people, {
      signal: ctrl.signal,
    });
    if (skeletonPrepareController !== ctrl || ctrl.signal.aborted) return;
  } catch (error) {
    if (
      skeletonPrepareController !== ctrl ||
      error?.name === "AbortError" ||
      ctrl.signal.aborted
    ) {
      return;
    }
    console.warn("Pre-camera YOLO skeleton extraction failed:", error);
    toast("Chưa tạo được khung xương mẫu trước, sẽ thử lại khi mở camera.");
  } finally {
    if (skeletonPrepareController === ctrl) {
      stopThinkingTextCycle("skeleton");
      skeletonPrepareController = null;
      state.camera.skeletonPreparing = false;
      persistSession({ syncMedia: true });
      if (state.page === "capture") render();
    }
  }
}

// 5b) Stage 3: Post-Capture Similarity Check (d1-omni-2b Preview/Pose vs. Captured Photo)
async function runCaptureSimilarity() {
  const pose = currentPose();
  if (!pose || !state.capturedPhoto) return;
  const hasAiComposite = Boolean(
    state.aiPreviewByPose?.[pose.id] ||
      (state.previewImage && state.previewImage !== pose.previewUrl),
  );
  const referenceImage =
    state.aiPreviewByPose?.[pose.id] || state.previewImage || pose.previewUrl;
  if (!referenceImage) return;

  state.similarityLoading = true;
  state.similarityError = null;
  if (state.page === "result") render();

  try {
    const res = await evaluateCaptureSimilarity({
      previewImage: referenceImage,
      capturedImage: state.capturedPhoto,
      expectedPeople: state.people,
      referenceMode: hasAiComposite ? "composite" : "pose_template",
    });
    state.similarityResult = res;
    const coaching = buildSimilarityCoaching(res);
    state.retakeTitle = coaching.title;
    state.retakeNotes = [...coaching.tips];
  } catch (error) {
    console.warn("Stage 3 similarity check unavailable:", error);
    state.similarityError =
      "Chưa kết nối được dịch vụ chấm điểm AI (System-1). Đang hiển thị gợi ý chuẩn.";
  } finally {
    state.similarityLoading = false;
    persistSession({ syncMedia: false });
    if (state.page === "result") render();
  }
}

// 6) Final camera: flip front/back, hardware zoom, photo shutter.
async function cameraStart(facing) {
  state.camera.requesting = true;
  render();
  try {
    await openCamera(facing);
  } catch (error) {
    toast(
      error.name === "NotAllowedError"
        ? "Camera bị từ chối quyền. Hãy cho phép trong cài đặt trình duyệt."
        : error.message || "Không thể mở camera.",
    );
  } finally {
    state.camera.requesting = false;
    if (state.page === "capture") render();
  }
}
async function cameraFlip() {
  try {
    await flipCamera();
    render();
  } catch (error) {
    toast(
      "Không đổi được camera: " + (error.message || "camera không hỗ trợ."),
    );
  }
}
/** Hide secondary chrome before shutter. Canvas capture reads original video only. */
async function shutter() {
  if (!state.camera.stream || state.camera.capturing) return;
  cancelUXCountdown();
  stopRealtimePoseCheck();
  state.camera.capturing = true;
  const screen = $("#pxCameraScreen");
  screen?.classList.add("is-taking-photo");
  try {
    await new Promise((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(resolve)),
    );
    state.resultTab = "mine";
    state.capturedPhoto = captureCamera().dataUrl;
    state.photoTitle = "";
    state.retakeNotes = [];
    state.retakeTitle = "";
    state.similarityResult = null;
    state.similarityError = null;
    stopCamera();
    persistSession({ syncMedia: true });
    runCaptureSimilarity();
    toast("Đã chụp ảnh! Hãy kiểm tra kết quả.");
  } catch (error) {
    toast(error.message || "Không chụp được ảnh.");
  } finally {
    state.camera.capturing = false;
    render();
  }
}
function countdownShutter() {
  if (
    uxCountdownTimer !== null ||
    !state.camera.stream ||
    state.camera.capturing
  )
    return;
  let remaining = state.camera.timer;
  if (!remaining) {
    shutter();
    return;
  }
  const screen = $("#pxCameraScreen");
  screen?.classList.add("is-counting");
  const show = () => {
    if (state.page !== "capture" || !state.camera.stream) {
      cancelUXCountdown();
      return;
    }
    const node = $("#uxShutterCountdown");
    if (!node) {
      cancelUXCountdown();
      return;
    }
    if (remaining === 0) {
      cancelUXCountdown();
      node.hidden = true;
      screen?.classList.remove("is-counting");
      shutter();
      return;
    }
    node.hidden = false;
    node.textContent = String(remaining--);
    uxCountdownTimer = setTimeout(show, 1000);
  };
  show();
}
// 6b) When Retake is requested, navigate straight to camera and pin pose advice beside it.
function retakeWithNotes() {
  const feedback = retakeCoaching();
  state.retakeTitle = feedback.title;
  state.retakeNotes = [...feedback.tips];
  state.capturedPhoto = null;
  state.similarityResult = null;
  state.similarityError = null;
  persistSession({ syncMedia: true });
  navigate("capture");
  cameraStart();
  toast("Xem gợi ý điều chỉnh ngay trên màn hình camera.");
}
// 7) Library operations.
async function refreshLibrary() {
  const token = ++state.libraryToken;
  state.libraryLoading = true;
  render();
  try {
    const albums = await readAlbums(albumOwner());
    if (state.page === "library" && state.libraryToken === token)
      state.albums = albums;
  } catch (error) {
    console.error(error);
    toast("Không thể tải thư viện.");
  } finally {
    if (state.page === "library" && state.libraryToken === token) {
      state.libraryLoading = false;
      render();
    }
  }
}
async function approve() {
  if (state.busy || !state.capturedPhoto || !currentPose()) return;
  const raw = document.querySelector("#photoTitle")?.value ?? state.photoTitle;
  const error = validatePhotoTitle(raw);
  if (error) {
    const output = $("#photoTitleError"),
      field = $("#photoTitle");
    if (output) {
      output.textContent = error;
      output.hidden = false;
    }
    field?.setAttribute("aria-invalid", "true");
    field?.focus();
    return;
  }
  const title = normalizePhotoTitle(raw);
  state.photoTitle = title;
  state.busy = true;
  render();
  const pose = currentPose(),
    album = {
      id: crypto.randomUUID?.() || String(Date.now()),
      createdAt: Date.now(),
      title,
      people: state.people,
      style: state.style,
      poseId: pose.id,
      poseTitle: pose.title,
      photos: [state.capturedPhoto],
    };
  try {
    await storeAlbum(album, albumOwner());
    state.capturedPhoto = null;
    state.photoTitle = "";
    state.similarityResult = null;
    persistSession({ syncMedia: true });
    toast(`Đã lưu “${title}” vào thư viện.`);
    navigate("library");
  } catch (error) {
    console.error(error);
    toast("Không thể lưu ảnh, hãy kiểm tra bộ nhớ thiết bị.");
  } finally {
    state.busy = false;
    if (state.page === "result") render();
  }
}
function albumById(id) {
  return state.albums.find((a) => a.id === id);
}
function viewAlbum(id) {
  const a = albumById(id);
  if (!a) return;
  showModal(
    `<h2>${safe(a.title || a.poseTitle || "Ảnh chưa đặt tên")}</h2><p>${dateDisplay(a.createdAt)} · ${a.people} người · ${safe(a.style)}</p>${photoGrid(a.photos, "modal-image-grid")}<div class="modal-actionbar"><button class="btn btn-outline" data-action="download-album" data-id="${safe(a.id)}">Tải ảnh</button><button class="btn btn-primary" data-action="modal-close">Đóng</button></div>`,
  );
}
function downloadAlbum(id) {
  const a = albumById(id);
  if (!a) return;
  const link = document.createElement("a");
  link.href = a.photos[0];
  link.download = filenameFromTitle(a.title || a.poseTitle, id, a.photos[0]);
  document.body.appendChild(link);
  link.click();
  link.remove();
}
function confirmDelete(id) {
  const a = albumById(id);
  if (!a) return;
  showModal(
    `<h2>Xóa bộ ảnh?</h2><p>“${safe(a.title || a.poseTitle || "Ảnh này")}” sẽ bị xóa khỏi thiết bị này. Không thể hoàn tác.</p><div class="modal-actionbar"><button class="btn btn-outline" data-action="modal-close">Hủy</button><button class="btn btn-danger" data-action="confirm-delete" data-id="${safe(id)}">Xóa ảnh</button></div>`,
  );
}
function modalClose() {
  closeModal();
  stopInputCamera();
}

// 8) Delegate interactions from screen components. Every visible button has a handler.
main.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-action]");
  if (!button || button.disabled) return;
  switch (button.dataset.action) {
    case "set-count":
      setConfig("people", button.dataset.count);
      break;
    case "wizard-next":
      state.wizardStep = Math.min(3, state.wizardStep + 1);
      persistSession({ syncMedia: false, replaceHash: false });
      render();
      break;
    case "wizard-back":
      state.wizardStep = Math.max(1, state.wizardStep - 1);
      persistSession({ syncMedia: false, replaceHash: false });
      render();
      break;
    case "start-wizard":
      state.wizardStep = 1;
      navigate("home");
      break;
    case "cancel-suggestions":
      cancelSuggestions();
      break;
    case "cancel-skeleton-prepare":
      cancelSkeletonPrepare();
      break;
    case "carousel-prev":
      moveCarousel(-1);
      break;
    case "carousel-next":
      moveCarousel(1);
      break;
    case "carousel-to":
      moveCarousel(0, Number(button.dataset.index));
      break;
    case "load-more-poses": {
      const currentClicks = Math.min(
        MAX_POSE_LOAD_MORE_CLICKS,
        Math.max(0, Number(state.poseLoadMoreClicks) || 0),
      );
      const total = poseList().length;
      const prevVisible = INITIAL_VISIBLE_POSES + currentClicks * LOAD_MORE_POSE_STEP;
      if (currentClicks < MAX_POSE_LOAD_MORE_CLICKS && prevVisible < total) {
        state.poseLoadMoreClicks = currentClicks + 1;
        state.poseIndex = prevVisible;
        persistSession({ syncMedia: false });
        render();
        if (
          state.aiCandidates.length > 0 &&
          state.backgroundPhoto &&
          state.groupPhoto
        ) {
          if (!suggestionsController || suggestionsController.signal.aborted) {
            suggestionsController = new AbortController();
          }
          void ensureSequentialPreviewQueue(suggestionsController);
        }
      }
      break;
    }
    case "retry-card-preview": {
      const id = button.dataset.id;
      const idx = state.aiCandidates.findIndex((c) => c.id === id);
      if (idx !== -1 && state.backgroundPhoto && state.groupPhoto) {
        state.aiPreviewStatusByPose[id] = "pending";
        delete state.aiPreviewErrorByPose[id];
        updatePoseCardInPlace(id, idx);
        if (!suggestionsController || suggestionsController.signal.aborted) {
          suggestionsController = new AbortController();
        }
        void ensureSequentialPreviewQueue(suggestionsController);
      }
      break;
    }
    case "open-pose-detail":
      showLocalPoseExample(button.dataset.id);
      break;
    case "back-poses":
      navigate("poses");
      break;
    case "retake-camera":
      state.capturedPhoto = null;
      state.photoTitle = "";
      state.similarityResult = null;
      persistSession({ syncMedia: true });
      render();
      await cameraStart();
      break;
    case "set-style":
      setConfig("style", button.dataset.style);
      break;
    case "workspace-details":
      state.workspaceExpanded =
        state.workspaceExpanded === button.dataset.workspace
          ? null
          : button.dataset.workspace;
      render();
      break;
    case "upload-input":
      beginUpload(button.dataset.kind);
      break;
    case "camera-input":
      await launchInputCamera(button.dataset.kind);
      break;
    case "retry-input-validation": {
      const kind = button.dataset.kind;
      const photo = kind === "background" ? state.backgroundPhoto : state.groupPhoto;
      if (photo && (kind === "background" || kind === "group")) await validateInputPhoto(kind, photo);
      break;
    }
    case "request-suggestions":
      await requestSuggestions();
      break;
    case "toggle-more":
      navigate("poses");
      break;
    case "open-pose-example":
      showLocalPoseExample(button.dataset.id);
      break;
    case "select-pose":
      await selectPose(button.dataset.id);
      break;
    case "back-home":
      navigate("home");
      break;
    case "go-camera":
      navigate("capture");
      break;
    case "open-camera":
      await cameraStart();
      break;
    case "flip-camera":
      await cameraFlip();
      break;
    case "capture-photo":
      countdownShutter();
      break;
    case "countdown-photo":
      countdownShutter();
      break;
    case "stop-camera":
      stopRealtimePoseCheck();
      stopCamera();
      render();
      break;
    case "toggle-pose-overlay":
      state.camera.showPoseOverlay = !state.camera.showPoseOverlay;
      render();
      break;
    case "toggle-realtime-pose":
      state.camera.realtimeCheckEnabled = !state.camera.realtimeCheckEnabled;
      if (!state.camera.realtimeCheckEnabled) {
        stopRealtimePoseCheck();
      }
      render();
      break;
    case "set-result-tab":
      state.resultTab = button.dataset.tab === "sample" ? "sample" : "mine";
      persistSession({ syncMedia: false });
      render();
      break;
    case "go-results":
      navigate("result");
      break;
    case "evaluate-similarity":
      await runCaptureSimilarity();
      break;
    case "retake":
      retakeWithNotes();
      break;
    case "dismiss-retake-notes":
      state.retakeNotes = [];
      state.retakeTitle = "";
      persistSession({ syncMedia: false });
      render();
      break;
    case "approve":
      await approve();
      break;
    case "view-album":
      viewAlbum(button.dataset.id);
      break;
    case "download-album":
      downloadAlbum(button.dataset.id);
      break;
    case "delete-album":
      confirmDelete(button.dataset.id);
      break;
  }
});
main.addEventListener("change", (event) => {
  if (state.page !== "library") return;
  if (event.target.id === "libraryStyleFilter") {
    state.libraryFilter = event.target.value;
    persistSession({ syncMedia: false });
    render();
  }
  if (event.target.id === "librarySort") {
    state.librarySort = event.target.value;
    persistSession({ syncMedia: false });
    render();
  }
});
main.addEventListener("input", async (event) => {
  if (event.target.id === "photoTitle") {
    state.photoTitle = event.target.value;
    persistSession({ syncMedia: false });
    event.target.removeAttribute("aria-invalid");
    const error = $("#photoTitleError");
    if (error) {
      error.hidden = true;
      error.textContent = "";
    }
    return;
  }
  if (event.target.id === "librarySearch") {
    state.librarySearch = event.target.value;
    persistSession({ syncMedia: false });
    const term = state.librarySearch.toLocaleLowerCase("vi");
    let visible = 0;
    document
      .querySelectorAll(".album-card[data-album-search]")
      .forEach((card) => {
        const shown = card.getAttribute("data-album-search").includes(term);
        card.hidden = !shown;
        if (shown) visible++;
      });
    const count = document.querySelector("#libraryResultCount");
    if (count)
      count.textContent = `${visible} / ${document.querySelectorAll(".album-card[data-album-search]").length} bộ ảnh`;
    const noMatches = document.querySelector("#uxInlineNoMatches");
    if (noMatches) noMatches.hidden = visible > 0;
    return;
  }
});
$("#modalRoot").addEventListener("click", async (event) => {
  if (event.target.matches("[data-backdrop]")) return modalClose();
  const button = event.target.closest("[data-action]");
  if (!button) return;
  switch (button.dataset.action) {
    case "modal-close":
      modalClose();
      break;
    case "resend-verification": {
      button.disabled = true;
      try {
        const result = await resendVerification({ email: pendingAuthEmail });
        authFeedback("#verifyFeedback", result.message, true);
      } catch (error) { authFeedback("#verifyFeedback", error.message); }
      finally { button.disabled = false; }
      break;
    }
    case "resend-reset": {
      button.disabled = true;
      try {
        const result = await forgotPassword({ email: pendingAuthEmail });
        authFeedback("#resetFeedback", result.message, true);
      } catch (error) { authFeedback("#resetFeedback", error.message); }
      finally { button.disabled = false; }
      break;
    }
    case "flip-input-camera": {
      button.disabled = true;
      try {
        await flipInputCamera();
        attachInputCamera();
        button.textContent =
          state.inputCameraFacing === "user"
            ? "Đổi sang cam sau"
            : "Đổi sang cam trước";
      } catch (error) {
        toast(
          "Không đổi được camera: " + (error.message || "camera không hỗ trợ."),
        );
      } finally {
        button.disabled = false;
      }
      break;
    }
    case "take-input-photo":
      takeInputPhoto();
      break;
    case "select-pose":
      await selectPose(button.dataset.id);
      break;
    case "download-album":
      downloadAlbum(button.dataset.id);
      break;
    case "confirm-delete":
      await deleteAlbum(button.dataset.id, albumOwner());
      modalClose();
      toast("Đã xóa ảnh.");
      refreshLibrary();
      break;
  }
});
$("#modalRoot").addEventListener("submit", async (event) => {
  const form = event.target;
  if (!["verifyEmailForm", "forgotPasswordForm", "resetPasswordForm"].includes(form.id)) return;
  event.preventDefault();
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    if (form.id === "verifyEmailForm") {
      const result = await verifyEmail({ email: pendingAuthEmail, code: $("#verifyCode").value.trim() });
      modalClose();
      authFeedback("#loginFeedback", result.message, true);
    } else if (form.id === "forgotPasswordForm") {
      const email = $("#forgotEmail").value.trim();
      const result = await forgotPassword({ email });
      resetPasswordModal(email, result.message);
    } else {
      const code = $("#resetCode").value.trim();
      const newPassword = $("#resetNewPassword").value;
      if (newPassword !== $("#resetConfirmPassword").value)
        throw new Error("Hai mật khẩu không khớp.");
      const result = await resetPassword({ email: pendingAuthEmail, code, newPassword });
      modalClose();
      showAuthView("login");
      authFeedback("#loginFeedback", result.message, true);
    }
  } catch (error) {
    const output = form.id === "verifyEmailForm" ? "#verifyFeedback" :
      form.id === "forgotPasswordForm" ? "#forgotFeedback" : "#resetFeedback";
    authFeedback(output, error.message);
  } finally { button.disabled = false; }
});
$("#loginForm").addEventListener("submit", submitLogin);
$("#signupForm").addEventListener("submit", submitSignup);
$("#guestBtn").addEventListener("click", () =>
  enterStudio({ name: "Khách trải nghiệm", guest: true }),
);
$("#registerBtn").addEventListener("click", () => showAuthView("signup"));
$("#backToLoginBtn").addEventListener("click", () => showAuthView("login"));
$("#resetPasswordBtn").addEventListener("click", forgotPasswordModal);

$("#logoutBtn").addEventListener("click", logout);
$("#brandLink").addEventListener("click", (event) => {
  event.preventDefault();
  navigate("home");
});
bottomNav.addEventListener("click", (event) => {
  const node = event.target.closest("[data-page]");
  if (node) navigate(node.dataset.page);
});
input.addEventListener("change", async () => {
  const file = input.files?.[0];
  input.value = "";
  await processFile(file);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && $("#modalRoot").children.length) modalClose();
});
let pinchStartDist = 0;
let pinchStartZoom = 1;
let pinchApplying = false;
let pinchQueuedZoom = null;

function touchDistance(t1, t2) {
  return Math.hypot(t2.clientX - t1.clientX, t2.clientY - t1.clientY);
}

async function flushPinchZoom(targetZoom) {
  pinchQueuedZoom = targetZoom;
  if (pinchApplying) return;
  pinchApplying = true;
  try {
    while (pinchQueuedZoom !== null) {
      const next = pinchQueuedZoom;
      pinchQueuedZoom = null;
      await setZoom(next).catch(() => {});
    }
  } finally {
    pinchApplying = false;
  }
}

main.addEventListener(
  "touchstart",
  (event) => {
    if (
      state.page !== "capture" ||
      !state.camera.stream ||
      state.capturedPhoto ||
      event.touches.length !== 2
    ) {
      return;
    }
    if (event.target.closest("button, a, input, aside")) return;
    pinchStartDist = touchDistance(event.touches[0], event.touches[1]);
    pinchStartZoom = state.camera.zoom || 1;
  },
  { passive: true },
);

main.addEventListener(
  "touchmove",
  (event) => {
    if (
      state.page !== "capture" ||
      !state.camera.stream ||
      state.capturedPhoto ||
      event.touches.length !== 2 ||
      pinchStartDist <= 0
    ) {
      return;
    }
    event.preventDefault();
    const dist = touchDistance(event.touches[0], event.touches[1]);
    const ratio = dist / pinchStartDist;
    const minZ = Number(state.camera.minZoom) || 1;
    const maxZ = Number(state.camera.maxZoom) || 3;
    const nextZoom = Math.min(maxZ, Math.max(minZ, pinchStartZoom * ratio));
    void flushPinchZoom(nextZoom);
  },
  { passive: false },
);

for (const endEvt of ["touchend", "touchcancel"]) {
  main.addEventListener(
    endEvt,
    (event) => {
      if (event.touches.length < 2) {
        pinchStartDist = 0;
      }
    },
    { passive: true },
  );
}
window.addEventListener("hashchange", () => {
  if (!state.user) return;
  const parsed = parseUrlHash();
  if (!parsed) return;
  if (parsed.page === "home" && parsed.wizardStep) {
    state.wizardStep = parsed.wizardStep;
  }
  if (canEnter(parsed.page)) {
    if (
      parsed.page !== state.page ||
      (parsed.page === "home" && parsed.wizardStep)
    ) {
      navigate(parsed.page, { pushHistory: false });
    }
  }
});
window.addEventListener("beforeunload", () => {
  stopRealtimePoseCheck();
  stopCamera();
  stopInputCamera();
});
initAppearance();
signupValidator.update();
try {
  const guest = JSON.parse(
    sessionStorage.getItem("poseximi-v31-guest") || "null",
  );
  if (guest?.guest) void enterStudio(guest, { restore: true });
} catch {}
if (!state.user) {
  currentAccount()
    .then(({ user }) => {
      if (user && !state.user)
        void enterStudio(
          { id: user.id, name: user.username, email: user.email },
          { restore: true },
        );
    })
    .catch(() => {});
}

decorateIcons(document);
