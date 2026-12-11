import { randomUUID } from "node:crypto";
import { mkdir, readFile, unlink, writeFile } from "node:fs/promises";
import { resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { jsonError, sameOrigin } from "./request-guards.mjs";
import { hashSessionToken } from "./security.mjs";
import { recordAudit } from "./audit.mjs";

const DEFAULT_STORAGE_DIR = fileURLToPath(new URL("./uploads/user-images", import.meta.url));
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const MAX_BODY_BYTES = 15 * 1024 * 1024;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const DATA_URL_RE = /^data:(image\/(?:jpeg|png|webp|avif));base64,([A-Za-z0-9+/=]+)$/;
const MIME_TO_EXT = {
  "image/jpeg": "jpg",
  "image/png": "png",
  "image/webp": "webp",
  "image/avif": "avif",
};

function sendJson(res, status, data) {
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
  });
  res.end(JSON.stringify(data));
}

function getSessionCookie(req) {
  return (req.headers.cookie || "")
    .split(";")
    .map((part) => part.trim())
    .find((part) => part.startsWith("poseximi_session="))
    ?.slice("poseximi_session=".length);
}

async function authenticateUser(req, pool) {
  const token = getSessionCookie(req);
  if (!token || token.length > 200) return null;
  const found = await pool.query(
    `SELECT u.user_id, u.email, u.username, u.is_verified
     FROM user_sessions s JOIN users u ON u.user_id = s.user_id
     WHERE s.refresh_token_hash = $1 AND s.expires_at > NOW() AND u.is_verified = TRUE
     LIMIT 1`,
    [hashSessionToken(token)],
  );
  return found.rows[0] || null;
}

async function readJsonBody(req, maxBodyBytes) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > maxBodyBytes) {
      const err = new Error("Ảnh hoặc dữ liệu gửi lên quá lớn.");
      err.status = 413;
      throw err;
    }
    chunks.push(chunk);
  }
  let body;
  try {
    body = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
  } catch {
    const err = new Error("JSON không hợp lệ.");
    err.status = 400;
    throw err;
  }
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    const err = new Error("Dữ liệu JSON phải là object.");
    err.status = 400;
    throw err;
  }
  return body;
}

function parseDataUrl(dataUrl, maxBytes) {
  const match = DATA_URL_RE.exec(String(dataUrl || "").trim());
  if (!match) {
    const err = new Error("Định dạng ảnh không hợp lệ (chỉ nhận JPG, PNG, WebP hoặc AVIF).");
    err.status = 400;
    throw err;
  }
  const mimeType = match[1].toLowerCase();
  const buffer = Buffer.from(match[2], "base64");
  if (!buffer.length || buffer.length > maxBytes) {
    const err = new Error("Kích thước ảnh không hợp lệ hoặc vượt quá 10 MB.");
    err.status = buffer.length > maxBytes ? 413 : 400;
    throw err;
  }
  return { mimeType, ext: MIME_TO_EXT[mimeType], buffer };
}

function safeStoragePath(baseDir, storageKey) {
  const base = resolve(baseDir);
  const full = resolve(base, storageKey);
  if (!full.startsWith(base + sep)) {
    throw new Error("Invalid storage key");
  }
  return full;
}

function toAlbumDto(row) {
  return {
    id: row.image_id,
    createdAt: new Date(row.created_at).getTime(),
    title: row.title || row.pose_title || "Ảnh chưa đặt tên",
    people: Number(row.people) || 2,
    style: row.style || "Casual",
    poseId: row.pose_id || null,
    poseTitle: row.pose_title || null,
    photos: [`./api/images/${row.image_id}/file`],
  };
}

/**
 * Authenticated user library API backed by PostgreSQL (`user_images`) and local disk storage.
 */
export function createImagesHandler({
  pool,
  storageDir = process.env.IMAGE_STORAGE_DIR || DEFAULT_STORAGE_DIR,
  maxBytes = MAX_IMAGE_BYTES,
  maxBodyBytes = MAX_BODY_BYTES,
} = {}) {
  if (!pool) throw new Error("Database pool is required for images handler.");
  const baseDir = resolve(storageDir);

  return async (req, res, path) => {
    try {
      if (["POST", "DELETE", "PUT", "PATCH"].includes(req.method) && !sameOrigin(req)) {
        await recordAudit(pool, { req, action: "security.origin_blocked", status: 403, path });
        return jsonError(res, 403, "Yêu cầu từ nguồn không hợp lệ.");
      }

      const user = await authenticateUser(req, pool);
      if (!user) {
        await recordAudit(pool, { req, action: "image.unauthorized", status: 401, path });
        return jsonError(res, 401, "Vui lòng đăng nhập để sử dụng thư viện.");
      }

      if (path === "/api/images") {
        if (req.method === "GET") {
          const result = await pool.query(
            `SELECT image_id, title, style, people, pose_id, pose_title, created_at
             FROM user_images
             WHERE user_id = $1
             ORDER BY created_at DESC`,
            [user.user_id],
          );
          return sendJson(res, 200, { albums: result.rows.map(toAlbumDto) });
        }

        if (req.method === "POST") {
          const body = await readJsonBody(req, maxBodyBytes);
          const rawDataUrl = body.dataUrl || body.photos?.[0];
          const { mimeType, ext, buffer } = parseDataUrl(rawDataUrl, maxBytes);

          const title = String(body.title || "").trim().slice(0, 120);
          if (!title) {
            return jsonError(res, 400, "Hãy đặt tên bức ảnh trước khi lưu.");
          }
          const style = String(body.style || "Casual").trim().slice(0, 50) || "Casual";
          const people = Math.min(10, Math.max(1, Number.parseInt(body.people, 10) || 2));
          const poseId = body.poseId ? String(body.poseId).slice(0, 200) : null;
          const poseTitle = body.poseTitle ? String(body.poseTitle).slice(0, 200) : null;
          const width = Number.isInteger(body.width) && body.width > 0 ? body.width : null;
          const height = Number.isInteger(body.height) && body.height > 0 ? body.height : null;

          const imageId = randomUUID();
          const storageKey = `${user.user_id}/${imageId}.${ext}`;
          const filePath = safeStoragePath(baseDir, storageKey);
          const userDir = safeStoragePath(baseDir, String(user.user_id));

          await mkdir(userDir, { recursive: true });
          await writeFile(filePath, buffer);

          try {
            const inserted = await pool.query(
              `INSERT INTO user_images
               (image_id, user_id, file_name, storage_key, mime_type, file_size_bytes, width, height, title, style, people, pose_id, pose_title)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
               RETURNING image_id, title, style, people, pose_id, pose_title, created_at`,
              [
                imageId,
                user.user_id,
                `${imageId}.${ext}`,
                storageKey,
                mimeType,
                buffer.length,
                width,
                height,
                title,
                style,
                people,
                poseId,
                poseTitle,
              ],
            );
            await recordAudit(pool, {
              req,
              userId: user.user_id,
              action: "image.upload",
              status: 201,
              path,
              meta: { imageId, mimeType, bytes: buffer.length },
            });
            return sendJson(res, 201, { album: toAlbumDto(inserted.rows[0]) });
          } catch (dbErr) {
            await unlink(filePath).catch(() => {});
            throw dbErr;
          }
        }

        return jsonError(res, 405, "Phương thức không được hỗ trợ.", { Allow: "GET, POST" });
      }

      const fileMatch = /^\/api\/images\/([^/]+)\/file$/.exec(path);
      if (fileMatch) {
        if (!["GET", "HEAD"].includes(req.method)) {
          return jsonError(res, 405, "Phương thức không được hỗ trợ.", { Allow: "GET, HEAD" });
        }
        const imageId = fileMatch[1];
        if (!UUID_RE.test(imageId)) {
          return jsonError(res, 404, "Không tìm thấy ảnh.");
        }
        const found = await pool.query(
          `SELECT storage_key, mime_type, file_size_bytes
           FROM user_images
           WHERE image_id = $1 AND user_id = $2
           LIMIT 1`,
          [imageId, user.user_id],
        );
        const row = found.rows[0];
        if (!row) return jsonError(res, 404, "Không tìm thấy ảnh.");

        const filePath = safeStoragePath(baseDir, row.storage_key);
        let fileBuffer;
        try {
          fileBuffer = await readFile(filePath);
        } catch (err) {
          if (err.code === "ENOENT") return jsonError(res, 404, "Không tìm thấy tệp ảnh.");
          throw err;
        }
        res.writeHead(200, {
          "Content-Type": row.mime_type,
          "Content-Length": fileBuffer.length,
          "Cache-Control": "private, max-age=3600",
          "X-Content-Type-Options": "nosniff",
        });
        return res.end(req.method === "HEAD" ? undefined : fileBuffer);
      }

      const itemMatch = /^\/api\/images\/([^/]+)$/.exec(path);
      if (itemMatch) {
        if (req.method !== "DELETE") {
          return jsonError(res, 405, "Phương thức không được hỗ trợ.", { Allow: "DELETE" });
        }
        const imageId = itemMatch[1];
        if (!UUID_RE.test(imageId)) {
          return jsonError(res, 404, "Không tìm thấy ảnh.");
        }
        const deleted = await pool.query(
          `DELETE FROM user_images
           WHERE image_id = $1 AND user_id = $2
           RETURNING storage_key`,
          [imageId, user.user_id],
        );
        const row = deleted.rows[0];
        if (!row) return jsonError(res, 404, "Không tìm thấy ảnh.");

        const filePath = safeStoragePath(baseDir, row.storage_key);
        await unlink(filePath).catch((err) => {
          if (err.code !== "ENOENT") console.error("Failed to unlink image:", err.message);
        });
        await recordAudit(pool, {
          req,
          userId: user.user_id,
          action: "image.delete",
          status: 200,
          path,
          meta: { imageId },
        });
        return sendJson(res, 200, { ok: true, id: imageId });
      }

      return jsonError(res, 404, "API không tồn tại.");
    } catch (error) {
      if (error.status) return jsonError(res, error.status, error.message);
      console.error("Images API error:", error.message);
      return jsonError(res, 500, "Không thể xử lý yêu cầu thư viện ảnh.");
    }
  };
}
