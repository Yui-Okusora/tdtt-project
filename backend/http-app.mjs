import { createReadStream } from "node:fs";
import { readFile, realpath, stat } from "node:fs/promises";
import { extname, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { jsonError } from "./request-guards.mjs";

const ROOT = fileURLToPath(new URL("../", import.meta.url));
const MIME = {
  ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
  ".png": "image/png", ".svg": "image/svg+xml", ".webp": "image/webp",
  ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".json": "application/json",
  ".mp4": "video/mp4", ".webm": "video/webm",
  ".webmanifest": "application/manifest+json", ".ico": "image/x-icon",
};

function parseByteRange(header, size) {
  if (!header || !size) return null;
  const match = /^bytes=(\d*)-(\d*)$/i.exec(String(header).trim());
  if (!match || (!match[1] && !match[2])) return { invalid: true };
  let start;
  let end;
  if (!match[1]) {
    const suffix = Number(match[2]);
    if (!Number.isInteger(suffix) || suffix <= 0) return { invalid: true };
    start = Math.max(0, size - suffix);
    end = size - 1;
  } else {
    start = Number(match[1]);
    end = match[2] ? Math.min(Number(match[2]), size - 1) : size - 1;
  }
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= size || start > end) {
    return { invalid: true };
  }
  return { start, end };
}

export function addSecurityHeaders(res, { https = process.env.APP_ORIGIN?.startsWith("https://") } = {}) {
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("X-Frame-Options", "DENY");
  res.setHeader("Referrer-Policy", "strict-origin-when-cross-origin");
  res.setHeader("Permissions-Policy", "camera=(self), microphone=(), geolocation=()");
  res.setHeader("Cross-Origin-Opener-Policy", "same-origin");
  res.setHeader("Content-Security-Policy", [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net",
    "font-src 'self' data: https://fonts.gstatic.com https://cdn.jsdelivr.net",
    "img-src 'self' data: blob:", "media-src 'self' blob:",
    "connect-src 'self'", "worker-src 'self'", "form-action 'self'",
    "base-uri 'self'", "object-src 'none'", "frame-ancestors 'none'",
  ].join("; "));
  if (https) res.setHeader("Strict-Transport-Security", "max-age=31536000");
}

export async function serveFrontend(req, res, path, root = ROOT) {
  if (!["GET", "HEAD"].includes(req.method)) {
    return jsonError(res, 405, "Phương thức không được hỗ trợ.", { Allow: "GET, HEAD" });
  }
  let requested;
  try { requested = decodeURIComponent(path); }
  catch { return jsonError(res, 400, "Đường dẫn không hợp lệ."); }
  const visible = requested === "/" || ["/index.html", "/sw.js", "/manifest.webmanifest"].includes(requested)
    || ["/js/", "/css/", "/assets/"].some((prefix) => requested.startsWith(prefix));
  if (!visible || requested.includes("\\") || requested.split("/").some((part) => part.startsWith("."))) {
    return jsonError(res, 404, "Không tìm thấy tài nguyên.");
  }
  const base = resolve(root);
  const full = resolve(base, `.${requested === "/" ? "/index.html" : requested}`);
  if (full !== resolve(base, "index.html") && !full.startsWith(base + sep)) {
    return jsonError(res, 403, "Không có quyền truy cập.");
  }
  try {
    const actual = await realpath(full);
    if (actual !== resolve(base, "index.html") && !actual.startsWith(base + sep)) {
      return jsonError(res, 403, "Không có quyền truy cập.");
    }
    const file = await stat(actual);
    if (!file.isFile()) return jsonError(res, 404, "Không tìm thấy tài nguyên.");
    const ext = extname(full);
    const noCache =
      path === "/sw.js" ||
      path === "/index.html" ||
      path === "/" ||
      [".js", ".mjs", ".css"].includes(ext);
    const headers = {
      "Content-Type": MIME[ext] || "application/octet-stream",
      "Cache-Control": noCache ? "no-cache" : "public, max-age=3600",
      "Accept-Ranges": "bytes",
    };
    const range = parseByteRange(req.headers.range, file.size);
    if (range?.invalid) {
      res.writeHead(416, { ...headers, "Content-Range": `bytes */${file.size}` });
      return res.end();
    }
    if (range) {
      const length = range.end - range.start + 1;
      res.writeHead(206, {
        ...headers,
        "Content-Range": `bytes ${range.start}-${range.end}/${file.size}`,
        "Content-Length": length,
      });
      if (req.method === "HEAD") return res.end();
      const stream = createReadStream(actual, { start: range.start, end: range.end });
      stream.on("error", () => { if (!res.destroyed) res.destroy(); });
      return stream.pipe(res);
    }
    headers["Content-Length"] = file.size;
    res.writeHead(200, headers);
    if (req.method === "HEAD") return res.end();
    if (file.size > 512 * 1024) {
      const stream = createReadStream(actual);
      stream.on("error", () => { if (!res.destroyed) res.destroy(); });
      return stream.pipe(res);
    }
    res.end(await readFile(actual));
  } catch (error) {
    if (error.code === "ENOENT" || error.code === "ENOTDIR") return jsonError(res, 404, "Không tìm thấy tài nguyên.");
    throw error;
  }
}

export function createRequestHandler({ auth, ai, images, pool }) {
  return async (req, res) => {
    addSecurityHeaders(res);
    let path;
    let hasQuery;
    try {
      const parsed = new URL(req.url || "/", "http://localhost");
      path = parsed.pathname;
      hasQuery = Boolean(parsed.search);
    } catch { return jsonError(res, 400, "URL không hợp lệ."); }
    // API secrets belong in POST bodies, never URLs, browser history or access logs.
    if (path.startsWith("/api/") && hasQuery) {
      return jsonError(res, 400, "Không gửi thông tin API bằng query string.");
    }
    try {
      if (path === "/healthz") {
        if (!(["GET", "HEAD"].includes(req.method))) return jsonError(res, 405, "Phương thức không được hỗ trợ.", { Allow: "GET, HEAD" });
        res.writeHead(200, { "Content-Type": "application/json", "Cache-Control": "no-store" });
        return res.end(req.method === "HEAD" ? undefined : JSON.stringify({ status: "ok", service: "poseximi-node" }));
      }
      if (path === "/readyz") {
        if (!(["GET", "HEAD"].includes(req.method))) return jsonError(res, 405, "Phương thức không được hỗ trợ.", { Allow: "GET, HEAD" });
        try { await pool.query("SELECT 1"); }
        catch { return jsonError(res, 503, "Database chưa sẵn sàng."); }
        res.writeHead(200, { "Content-Type": "application/json", "Cache-Control": "no-store" });
        return res.end(req.method === "HEAD" ? undefined : JSON.stringify({ status: "ready", database: "ok" }));
      }
      if (path.startsWith("/api/auth/")) return await auth(req, res, path);
      if (images && (path === "/api/images" || path.startsWith("/api/images/"))) {
        return await images(req, res, path);
      }
      if (path === "/api/v1" || path.startsWith("/api/v1/")) return await ai(req, res);
      if (path.startsWith("/api/")) return jsonError(res, 404, "API không tồn tại.");
      return await serveFrontend(req, res, path);
    } catch (error) {
      console.error("Gateway error:", error.message);
      return jsonError(res, 500, "Có lỗi máy chủ.");
    }
  };
}
