/** Camera streams, flipping lenses and hardware-supported zoom. */
import { state } from "../state.js";
import { imageToJpeg } from "./images.js";

/** Stops ONLY the final-photo camera, not the separate home input-photo camera. */
export function stopCamera() {
  state.camera.stream?.getTracks().forEach((t) => t.stop());
  state.camera.stream = null;
  state.camera.zoom = 1;
  state.camera.digitalZoom = 1;
  state.camera.zoomSupported = false;
}
function readZoom(stream) {
  const track = stream.getVideoTracks()[0];
  const caps = track?.getCapabilities?.() || {};
  if (
    caps.zoom &&
    Number.isFinite(caps.zoom.min) &&
    Number.isFinite(caps.zoom.max) &&
    caps.zoom.max > caps.zoom.min
  ) {
    state.camera.zoomSupported = true;
    state.camera.minZoom = caps.zoom.min;
    state.camera.maxZoom = caps.zoom.max;
    state.camera.zoom = Math.min(caps.zoom.max, Math.max(caps.zoom.min, 1));
    state.camera.digitalZoom = 1;
  } else {
    state.camera.zoomSupported = false;
    state.camera.minZoom = 1;
    state.camera.maxZoom = 3;
    state.camera.zoom = 1;
    state.camera.digitalZoom = 1;
  }
}
export function applyVideoZoomTransform() {
  if (typeof document === "undefined") return;
  const video = document.querySelector("#liveVideo");
  if (!video) return;
  const isSelfie = state.camera.facing === "user";
  const z = state.camera.zoomSupported ? 1 : Math.max(1, Number(state.camera.digitalZoom) || 1);
  if (isSelfie) {
    video.style.transform = z > 1 ? `scaleX(-1) scale(${z})` : "";
  } else {
    video.style.transform = z > 1 ? `scale(${z})` : "";
  }
}
/** @param {"user"|"environment"} facing - Select selfie or rear physical camera. */
export async function openCamera(facing = state.camera.facing) {
  if (!navigator.mediaDevices?.getUserMedia)
    throw new Error("Camera chỉ khả dụng qua HTTPS hoặc localhost.");
  stopCamera();
  const stream = await navigator.mediaDevices.getUserMedia({
    video: {
      facingMode: { ideal: facing },
      width: { ideal: 1920 },
      height: { ideal: 1080 },
    },
    audio: false,
  });
  state.camera.stream = stream;
  state.camera.facing = facing;
  readZoom(stream);
  return stream;
}
export async function flipCamera() {
  return openCamera(state.camera.facing === "user" ? "environment" : "user");
}
/** @param {number} value - Hardware-supported zoom or digital zoom fallback in [minZoom,maxZoom]. */
export async function setZoom(value) {
  const track = state.camera.stream?.getVideoTracks()[0];
  if (!track) return false;
  const minZ = Number(state.camera.minZoom) || 1;
  const maxZ = Number(state.camera.maxZoom) || 3;
  const zoom = Math.min(maxZ, Math.max(minZ, Number(value) || 1));
  if (state.camera.zoomSupported) {
    try {
      await track.applyConstraints({ advanced: [{ zoom }] });
      state.camera.zoom = zoom;
      state.camera.digitalZoom = 1;
      applyVideoZoomTransform();
      return true;
    } catch {
      // Fall back to smooth digital zoom if hardware constraint rejects a mid-gesture value.
    }
  }
  state.camera.zoom = zoom;
  state.camera.digitalZoom = zoom;
  applyVideoZoomTransform();
  return true;
}
export function captureCamera() {
  const video = document.querySelector("#liveVideo");
  if (!video?.videoWidth) throw new Error("Camera chưa sẵn sàng, hãy thử lại.");
  return imageToJpeg(video, {
    mirror: state.camera.facing === "user",
    filename: "Ảnh chụp",
    zoom: state.camera.zoomSupported ? 1 : state.camera.digitalZoom,
  });
}
/** @param {"group"|"background"} kind - Type of home input photo. */
export async function openInputCamera(
  kind,
  facing = kind === "background" ? "environment" : "user",
) {
  if (!navigator.mediaDevices?.getUserMedia)
    throw new Error("Camera cần HTTPS hoặc localhost.");
  stopInputCamera();
  state.inputCameraKind = kind;
  state.inputCameraFacing = facing === "environment" ? "environment" : "user";
  state.inputCameraStream = await navigator.mediaDevices.getUserMedia({
    video: {
      facingMode: { ideal: state.inputCameraFacing },
    },
    audio: false,
  });
  return state.inputCameraStream;
}
export async function flipInputCamera() {
  const kind = state.inputCameraKind;
  if (!kind) return null;
  const nextFacing = state.inputCameraFacing === "user" ? "environment" : "user";
  return openInputCamera(kind, nextFacing);
}
export function attachInputCamera() {
  const video = document.querySelector("#inputLiveVideo");
  const stage = video?.closest(".modal-camera-stage");
  if (stage) {
    stage.classList.toggle("is-selfie", state.inputCameraFacing === "user");
  }
  if (video && state.inputCameraStream) {
    video.srcObject = state.inputCameraStream;
    video.play().catch(() => {});
  }
}
export function stopInputCamera() {
  state.inputCameraStream?.getTracks().forEach((t) => t.stop());
  state.inputCameraStream = null;
  state.inputCameraKind = null;
  state.inputCameraFacing = "user";
}
export function captureInput() {
  const video = document.querySelector("#inputLiveVideo");
  if (!video?.videoWidth) throw new Error("Camera chưa sẵn sàng.");
  return imageToJpeg(video, {
    mirror: state.inputCameraFacing === "user",
    filename: "Ảnh đầu vào",
  });
}
