/**
 * Offline gallery cache, isolated by authenticated account ID / guest session.
 * Important: browser-side storage is NOT a server-side security boundary.
 * Private multi-device galleries require authenticated storage APIs on the server.
 * Legacy unscoped albums are intentionally NOT exposed to another signed-in user.
 */
const STORE = "albums";
const safeScope = (owner) => String(owner || "guest").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 100) || "guest";
const dbName = (owner) => `poseximi-albums-v16-${safeScope(owner)}`;
const backupName = (owner) => `poseximi-fallback-v16-${safeScope(owner)}`;
const tombstoneName = (owner) => `poseximi-deleted-v16-${safeScope(owner)}`;

function openDB(owner) {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === "undefined") return reject(new Error("IndexedDB unavailable"));
    const request = indexedDB.open(dbName(owner), 1);
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(STORE))
        request.result.createObjectStore(STORE, { keyPath: "id" });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}
async function dbTransaction(owner, mode, value) {
  const db = await openDB(owner);
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, mode === "read" ? "readonly" : "readwrite");
      const store = tx.objectStore(STORE);
      const request = mode === "read" ? store.getAll()
        : mode === "put" ? store.put(value) : store.delete(value);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error("IndexedDB transaction aborted"));
    });
  } finally { db.close(); }
}
function readLocal(name, fallback = []) {
  try { const v = JSON.parse(localStorage.getItem(name) || "null"); return Array.isArray(v) ? v : fallback; }
  catch { return fallback; }
}
function writeLocal(name, value) { localStorage.setItem(name, JSON.stringify(value)); }

const IMAGES_API = "./api/images";

async function apiRequest(path = "", { method = "GET", body } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30_000);
  try {
    const response = await fetch(`${IMAGES_API}${path}`, {
      method,
      credentials: "same-origin",
      headers: body !== undefined ? { "Content-Type": "application/json" } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(payload.message || "Không thể đồng bộ dữ liệu lúc này. Vui lòng thử lại sau.");
      error.status = response.status;
      throw error;
    }
    return payload;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("Yêu cầu lưu ảnh hết thời gian xử lý.");
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export async function readAlbums(owner = "guest", { remote = false } = {}) {
  if (remote) {
    const payload = await apiRequest("", { method: "GET" });
    return Array.isArray(payload.albums) ? payload.albums : [];
  }
  let dbAlbums = [];
  try { dbAlbums = await dbTransaction(owner, "read"); }
  catch { /* fallback cache is still accessible */ }
  const all = new Map(readLocal(backupName(owner)).map((album) => [album.id, album]));
  dbAlbums.forEach((album) => all.set(album.id, album));
  const deleted = new Set(readLocal(tombstoneName(owner)));
  return [...all.values()].filter((album) => !deleted.has(album.id))
    .sort((a, b) => b.createdAt - a.createdAt);
}
export async function storeAlbum(album, owner = "guest", { remote = false } = {}) {
  if (!album?.id && !remote) throw new Error("Album ID is required");
  if (remote) {
    const dataUrl = album?.photos?.[0];
    if (!dataUrl) throw new Error("Không có dữ liệu ảnh để lưu.");
    const payload = await apiRequest("", {
      method: "POST",
      body: {
        title: album.title,
        people: album.people,
        style: album.style,
        poseId: album.poseId,
        poseTitle: album.poseTitle,
        dataUrl,
      },
    });
    return payload.album;
  }
  try { await dbTransaction(owner, "put", album); }
  catch {
    const all = new Map(readLocal(backupName(owner)).map((item) => [item.id, item]));
    all.set(album.id, album);
    writeLocal(backupName(owner), [...all.values()]);
  }
  writeLocal(tombstoneName(owner), readLocal(tombstoneName(owner)).filter((id) => id !== album.id));
  return album;
}
export async function deleteAlbum(id, owner = "guest", { remote = false } = {}) {
  if (remote) {
    await apiRequest(`/${encodeURIComponent(id)}`, { method: "DELETE" });
    return;
  }
  // Tombstone hides an album even when an IndexedDB deletion fails mid-transaction.
  const dead = new Set(readLocal(tombstoneName(owner)));
  dead.add(id);
  writeLocal(tombstoneName(owner), [...dead]);
  writeLocal(backupName(owner), readLocal(backupName(owner)).filter((a) => a.id !== id));
  try { await dbTransaction(owner, "delete", id); }
  catch { /* keep tombstone until DB access returns */ }
}
