/**
 * Persists active studio route, wizard progress, and transient session media
 * across browser refreshes (F5), isolated per account/guest owner.
 */
const SESSION_KEY = "poseximi-v31-session";
const DRAFT_STORE = "drafts";
const DRAFT_KEY = "active";
const VALID_PAGES = new Set(["home", "poses", "capture", "result", "library"]);

const safeScope = (owner) =>
  String(owner || "guest")
    .replace(/[^a-zA-Z0-9_-]/g, "")
    .slice(0, 100) || "guest";

const draftDbName = (owner) => `poseximi-session-draft-v17-${safeScope(owner)}`;

function openDraftDB(owner) {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === "undefined") {
      return reject(new Error("IndexedDB unavailable"));
    }
    const req = indexedDB.open(draftDbName(owner), 1);
    req.onupgradeneeded = () => {
      if (!req.result.objectStoreNames.contains(DRAFT_STORE)) {
        req.result.createObjectStore(DRAFT_STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function readDraftMedia(owner) {
  try {
    const db = await openDraftDB(owner);
    try {
      return await new Promise((resolve, reject) => {
        const tx = db.transaction(DRAFT_STORE, "readonly");
        const req = tx.objectStore(DRAFT_STORE).get(DRAFT_KEY);
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => reject(req.error);
      });
    } finally {
      db.close();
    }
  } catch {
    return null;
  }
}

async function writeDraftMedia(owner, media) {
  try {
    const db = await openDraftDB(owner);
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction(DRAFT_STORE, "readwrite");
        const req = tx.objectStore(DRAFT_STORE).put(media, DRAFT_KEY);
        req.onsuccess = () => resolve();
        req.onerror = () => reject(req.error);
        tx.onerror = () => reject(tx.error);
      });
    } finally {
      db.close();
    }
  } catch {
    // Ignore storage quota / private-mode IndexedDB errors gracefully.
  }
}

async function deleteDraftMedia(owner) {
  try {
    const db = await openDraftDB(owner);
    try {
      await new Promise((resolve, reject) => {
        const tx = db.transaction(DRAFT_STORE, "readwrite");
        const req = tx.objectStore(DRAFT_STORE).delete(DRAFT_KEY);
        req.onsuccess = () => resolve();
        req.onerror = () => reject(req.error);
      });
    } finally {
      db.close();
    }
  } catch {
    // Ignore cleanup errors.
  }
}

export function buildUrlHash(page, wizardStep = 1) {
  if (!VALID_PAGES.has(page)) return "#home";
  if (page === "home" && wizardStep > 1 && wizardStep <= 3) {
    return `#home/step-${wizardStep}`;
  }
  return `#${page}`;
}

export function parseUrlHash(hash = typeof location !== "undefined" ? location.hash : "") {
  const raw = String(hash || "").replace(/^#/, "").trim().toLowerCase();
  if (!raw) return null;
  const [pagePart, subPart] = raw.split("/");
  if (!VALID_PAGES.has(pagePart)) return null;
  const stepMatch = subPart?.match(/^step-([1-3])$/);
  return {
    page: pagePart,
    wizardStep: stepMatch ? Number(stepMatch[1]) : null,
  };
}

export function syncUrlHash(page, wizardStep = 1, { replace = false } = {}) {
  if (typeof window === "undefined" || typeof location === "undefined") return;
  const target = buildUrlHash(page, wizardStep);
  if (location.hash === target) return;
  try {
    if (replace) {
      history.replaceState(null, "", target);
    } else {
      history.pushState(null, "", target);
    }
  } catch {
    location.hash = target;
  }
}

export function clearUrlHash() {
  if (typeof window === "undefined" || typeof location === "undefined") return;
  if (!location.hash) return;
  try {
    history.replaceState(null, "", `${location.pathname}${location.search}`);
  } catch {
    location.hash = "";
  }
}

function serializeLightState(owner, state) {
  return {
    owner: safeScope(owner),
    page: VALID_PAGES.has(state.page) ? state.page : "home",
    wizardStep: Math.min(3, Math.max(1, Number(state.wizardStep) || 1)),
    people: Math.min(4, Math.max(1, Number(state.people) || 2)),
    style: state.style || "Casual",
    background: state.background || "studio",
    poseId: state.poseId || null,
    poseIndex: Math.max(0, Number(state.poseIndex) || 0),
    poseLoadMoreClicks: Math.min(2, Math.max(0, Number(state.poseLoadMoreClicks) || 0)),
    recommendationsReady: Boolean(state.recommendationsReady),
    suggestions: Array.isArray(state.suggestions) ? state.suggestions : [],
    aiAnalysis: state.aiAnalysis || null,
    aiValidation: state.aiValidation || { background: null, group: null },
    aiPreviewStatusByPose: state.aiPreviewStatusByPose || {},
    photoTitle: state.photoTitle || "",
    resultTab: state.resultTab === "sample" ? "sample" : "mine",
    libraryFilter: state.libraryFilter || "all",
    librarySort: state.librarySort === "oldest" ? "oldest" : "newest",
    librarySearch: state.librarySearch || "",
    similarityResult: state.similarityResult || null,
    retakeNotes: Array.isArray(state.retakeNotes) ? state.retakeNotes : [],
    retakeTitle: state.retakeTitle || "",
    updatedAt: Date.now(),
  };
}

export function saveSessionState(owner, state, { syncMedia = true } = {}) {
  if (!owner || typeof sessionStorage === "undefined") return;
  try {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(serializeLightState(owner, state)));
  } catch {
    // Ignore sessionStorage errors.
  }
  if (syncMedia) {
    void writeDraftMedia(owner, {
      backgroundPhoto: state.backgroundPhoto || null,
      groupPhoto: state.groupPhoto || null,
      capturedPhoto: state.capturedPhoto || null,
      previewImage: state.previewImage || null,
      aiCandidates: Array.isArray(state.aiCandidates) ? state.aiCandidates : [],
      aiPreviewByPose: state.aiPreviewByPose && typeof state.aiPreviewByPose === "object"
        ? state.aiPreviewByPose
        : {},
      poseSkeletonByPose: state.poseSkeletonByPose && typeof state.poseSkeletonByPose === "object"
        ? state.poseSkeletonByPose
        : {},
    });
  }
}

export async function loadSessionState(owner) {
  if (!owner || typeof sessionStorage === "undefined") return null;
  let light = null;
  try {
    const parsed = JSON.parse(sessionStorage.getItem(SESSION_KEY) || "null");
    if (parsed && parsed.owner === safeScope(owner)) {
      light = parsed;
    }
  } catch {
    light = null;
  }
  const media = await readDraftMedia(owner);
  if (!light && !media) return null;
  return { ...(light || {}), ...(media || {}) };
}

export async function clearSessionState(owner) {
  if (typeof sessionStorage !== "undefined") {
    try {
      sessionStorage.removeItem(SESSION_KEY);
    } catch {}
  }
  if (owner) {
    await deleteDraftMedia(owner);
  }
}
