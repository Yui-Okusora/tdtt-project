import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { randomUUID } from "node:crypto";
import { mkdtemp, rm, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createImagesHandler } from "../backend/images.mjs";
import { createRequestHandler } from "../backend/http-app.mjs";
import { hashSessionToken } from "../backend/security.mjs";

const PNG_1X1_DATA_URL =
  "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";

class MemoryImagesPool {
  constructor(users, sessions) {
    this.users = users;
    this.sessions = sessions;
    this.user_images = [];
    this.audit_logs = [];
  }
  async query(sql, p = []) {
    const statement = sql.trim().replace(/\s+/g, " ");
    if (statement.startsWith("SELECT u.user_id, u.email, u.username, u.is_verified FROM user_sessions")) {
      const session = this.sessions.find((s) => s.refresh_token_hash === p[0]);
      return {
        rows: this.users.filter((u) => u.user_id === session?.user_id && u.is_verified),
      };
    }
    if (statement.startsWith("SELECT image_id, title, style, people, pose_id, pose_title, created_at FROM user_images")) {
      return {
        rows: this.user_images
          .filter((img) => img.user_id === p[0])
          .sort((a, b) => b.created_at - a.created_at),
      };
    }
    if (statement.startsWith("INSERT INTO user_images")) {
      const row = {
        image_id: p[0],
        user_id: p[1],
        file_name: p[2],
        storage_key: p[3],
        mime_type: p[4],
        file_size_bytes: p[5],
        width: p[6],
        height: p[7],
        title: p[8],
        style: p[9],
        people: p[10],
        pose_id: p[11],
        pose_title: p[12],
        created_at: new Date(),
      };
      this.user_images.push(row);
      return { rows: [row] };
    }
    if (statement.startsWith("SELECT storage_key, mime_type, file_size_bytes FROM user_images")) {
      return {
        rows: this.user_images.filter((img) => img.image_id === p[0] && img.user_id === p[1]),
      };
    }
    if (statement.startsWith("DELETE FROM user_images")) {
      const idx = this.user_images.findIndex((img) => img.image_id === p[0] && img.user_id === p[1]);
      if (idx === -1) return { rows: [] };
      const [removed] = this.user_images.splice(idx, 1);
      return { rows: [{ storage_key: removed.storage_key }] };
    }
    if (statement.startsWith("INSERT INTO audit_logs")) {
      this.audit_logs.push({ user_id: p[0], action: p[1], status: p[2], ip_address: p[3], user_agent: p[4], path: p[5], meta: JSON.parse(p[6]) });
      return { rows: [] };
    }
    throw new Error(`Unmocked SQL: ${statement}`);
  }
}

async function listen(server) {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return `http://127.0.0.1:${server.address().port}`;
}

async function shutdown(server) {
  server.closeAllConnections?.();
  await new Promise((resolve) => server.close(resolve));
}

test("images API requires auth, stores file + DB metadata per user, serves file, and deletes both", async (t) => {
  const storageDir = await mkdtemp(join(tmpdir(), "poseximi-images-"));
  t.after(() => rm(storageDir, { recursive: true, force: true }));

  const userA = { user_id: randomUUID(), email: "a@example.com", username: "usera", is_verified: true };
  const userB = { user_id: randomUUID(), email: "b@example.com", username: "userb", is_verified: true };
  const tokenA = "session-token-a";
  const tokenB = "session-token-b";
  const pool = new MemoryImagesPool(
    [userA, userB],
    [
      { user_id: userA.user_id, refresh_token_hash: hashSessionToken(tokenA) },
      { user_id: userB.user_id, refresh_token_hash: hashSessionToken(tokenB) },
    ],
  );

  const images = createImagesHandler({ pool, storageDir });
  const handler = createRequestHandler({
    pool,
    images,
    auth: async (_req, res) => { res.writeHead(204); res.end(); },
    ai: async (_req, res) => { res.writeHead(204); res.end(); },
  });
  const server = http.createServer(handler);
  const base = await listen(server);
  t.after(() => shutdown(server));

  // Unauthenticated access blocked
  const unauth = await fetch(`${base}/api/images`);
  assert.equal(unauth.status, 401);

  // Cross-site POST blocked
  const crossSite = await fetch(`${base}/api/images`, {
    method: "POST",
    headers: {
      Cookie: `poseximi_session=${tokenA}`,
      "Content-Type": "application/json",
      "sec-fetch-site": "cross-site",
    },
    body: JSON.stringify({ title: "Test", dataUrl: PNG_1X1_DATA_URL }),
  });
  assert.equal(crossSite.status, 403);

  // User A saves an image
  const saveRes = await fetch(`${base}/api/images`, {
    method: "POST",
    headers: {
      Cookie: `poseximi_session=${tokenA}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      title: "Ảnh kỷ niệm Đà Lạt",
      people: 3,
      style: "Fashion",
      poseId: "pose-1",
      poseTitle: "Pose đứng chữ V",
      dataUrl: PNG_1X1_DATA_URL,
    }),
  });
  assert.equal(saveRes.status, 201);
  const savedPayload = await saveRes.json();
  assert.equal(savedPayload.album.title, "Ảnh kỷ niệm Đà Lạt");
  assert.equal(savedPayload.album.people, 3);
  assert.equal(savedPayload.album.style, "Fashion");
  assert.equal(savedPayload.album.photos[0], `./api/images/${savedPayload.album.id}/file`);
  assert.equal(pool.user_images.length, 1);

  const storedPath = join(storageDir, pool.user_images[0].storage_key);
  const fileStat = await stat(storedPath);
  assert.ok(fileStat.size > 0);

  // User A lists images
  const listA = await fetch(`${base}/api/images`, {
    headers: { Cookie: `poseximi_session=${tokenA}` },
  });
  assert.equal(listA.status, 200);
  const listAData = await listA.json();
  assert.equal(listAData.albums.length, 1);
  assert.equal(listAData.albums[0].id, savedPayload.album.id);

  // User B cannot see or fetch or delete User A's image
  const listB = await fetch(`${base}/api/images`, {
    headers: { Cookie: `poseximi_session=${tokenB}` },
  });
  assert.equal((await listB.json()).albums.length, 0);

  const fetchB = await fetch(`${base}/api/images/${savedPayload.album.id}/file`, {
    headers: { Cookie: `poseximi_session=${tokenB}` },
  });
  assert.equal(fetchB.status, 404);

  const deleteB = await fetch(`${base}/api/images/${savedPayload.album.id}`, {
    method: "DELETE",
    headers: { Cookie: `poseximi_session=${tokenB}` },
  });
  assert.equal(deleteB.status, 404);

  // User A can fetch the image binary
  const fetchA = await fetch(`${base}/api/images/${savedPayload.album.id}/file`, {
    headers: { Cookie: `poseximi_session=${tokenA}` },
  });
  assert.equal(fetchA.status, 200);
  assert.equal(fetchA.headers.get("content-type"), "image/png");
  assert.ok((await fetchA.arrayBuffer()).byteLength > 0);

  // User A deletes the image -> DB row & file on disk are removed
  const deleteA = await fetch(`${base}/api/images/${savedPayload.album.id}`, {
    method: "DELETE",
    headers: { Cookie: `poseximi_session=${tokenA}` },
  });
  assert.equal(deleteA.status, 200);
  assert.equal(pool.user_images.length, 0);
  await assert.rejects(() => stat(storedPath), { code: "ENOENT" });
});
