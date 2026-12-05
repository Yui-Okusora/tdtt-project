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

export async function readAlbums(owner = "guest") {
  let dbAlbums = [];
  try { dbAlbums = await dbTransaction(owner, "read"); }
  catch { /* fallback cache is still accessible */ }
  const all = new Map(readLocal(backupName(owner)).map((album) => [album.id, album]));
  dbAlbums.forEach((album) => all.set(album.id, album));
  const deleted = new Set(readLocal(tombstoneName(owner)));
  return [...all.values()].filter((album) => !deleted.has(album.id))
    .sort((a, b) => b.createdAt - a.createdAt);
}
export async function storeAlbum(album, owner = "guest") {
  if (!album?.id) throw new Error("Album ID is required");
  try { await dbTransaction(owner, "put", album); }
  catch {
    const all = new Map(readLocal(backupName(owner)).map((item) => [item.id, item]));
    all.set(album.id, album);
    writeLocal(backupName(owner), [...all.values()]);
  }
  writeLocal(tombstoneName(owner), readLocal(tombstoneName(owner)).filter((id) => id !== album.id));
}
export async function deleteAlbum(id, owner = "guest") {
  // Tombstone hides an album even when an IndexedDB deletion fails mid-transaction.
  const dead = new Set(readLocal(tombstoneName(owner)));
  dead.add(id);
  writeLocal(tombstoneName(owner), [...dead]);
  writeLocal(backupName(owner), readLocal(backupName(owner)).filter((a) => a.id !== id));
  try { await dbTransaction(owner, "delete", id); }
  catch { /* keep tombstone until DB access returns */ }
}
