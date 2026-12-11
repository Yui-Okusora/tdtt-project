import http from "node:http";
import https from "node:https";
import { AI_METHODS, jsonError, sameOrigin } from "./request-guards.mjs";
import { recordAudit } from "./audit.mjs";

const DEFAULT_AI_URL = "http://127.0.0.1:8001";
const PROXY_TIMEOUT_MS = 900_000;
const DEFAULT_BODY_LIMIT = 32 * 1024 * 1024; // two 10 MB images + multipart overhead
const HOP_BY_HOP = new Set([
  "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
  "te", "trailer", "transfer-encoding", "upgrade",
]);

/**
 * Same-origin API gateway for the optional Python AI service.
 * - No arbitrary URLs / methods can be proxied.
 * - Never forwards browser cookies, auth headers or hop-by-hop headers to Python.
 * - Limits multipart uploads, rejects cross-origin mutations and bounds concurrency.
 * - Production may require a valid logged-in session via `authorize` callback.
 */
export function createAiProxy({
  aiBaseUrl = process.env.AI_BACKEND_URL || DEFAULT_AI_URL,
  maxBodyBytes = DEFAULT_BODY_LIMIT,
  maxConcurrent = Number(process.env.AI_MAX_CONCURRENT || 34),
  authorize = async () => true,
  pool = null,
} = {}) {
  const target = new URL(aiBaseUrl);
  if (!["http:", "https:"].includes(target.protocol) || target.username || target.password || target.search || target.hash) {
    throw new Error("AI_BACKEND_URL must be an HTTP(S) service URL without credentials");
  }
  // Avoid a malformed environment value accidentally disabling concurrency limits.
  maxConcurrent = Number.isFinite(maxConcurrent) ? Math.min(64, Math.max(1, Math.floor(maxConcurrent))) : 34;
  const transport = target.protocol === "https:" ? https : http;
  const basePath = target.pathname.replace(/\/$/, "");
  let inFlight = 0;

  return async function handleAiProxy(req, res) {
    let pathname;
    try { pathname = new URL(req.url || "/", "http://localhost").pathname; }
    catch { return jsonError(res, 400, "URL không hợp lệ."); }
    if (new URL(req.url || "/", "http://localhost").search) {
      return jsonError(res, 400, "Không gửi thông tin API bằng query string.");
    }
    const method = AI_METHODS[pathname];
    if (!method) return jsonError(res, 404, "API không tồn tại.");
    if (req.method !== method) return jsonError(res, 405, "Phương thức không được hỗ trợ.", { Allow: method });
    if (method === "POST") {
      if (!sameOrigin(req)) {
        await recordAudit(pool, { req, action: "security.origin_blocked", status: 403, path: pathname });
        return jsonError(res, 403, "Origin không hợp lệ.");
      }
      if (!/^multipart\/form-data\s*;/i.test(req.headers["content-type"] || "")) {
        return jsonError(res, 415, "AI API chỉ nhận multipart/form-data.");
      }
      const contentLength = Number(req.headers["content-length"] || 0);
      if (!Number.isFinite(contentLength) || contentLength < 0 || contentLength > maxBodyBytes) {
        return jsonError(res, 413, "Ảnh gửi lên quá lớn (tối đa 32 MB mỗi yêu cầu).");
      }
    }
    try {
      if (!(await authorize(req, pathname))) {
        await recordAudit(pool, { req, action: "ai.unauthorized", status: 401, path: pathname });
        return jsonError(res, 401, "Cần đăng nhập để sử dụng AI.");
      }
    } catch (e) {
      console.error("AI authorization failed:", e.message);
      return jsonError(res, 503, "Tạm thời không xác minh được phiên đăng nhập.");
    }
    if (inFlight >= maxConcurrent) {
      await recordAudit(pool, { req, action: "ai.busy", status: 503, path: pathname, meta: { inFlight, maxConcurrent } });
      return jsonError(
        res,
        503,
        "AI đang xử lý nhiều yêu cầu. Vui lòng thử lại sau.",
        { "Retry-After": "2" },
        { code: "AI_BUSY" },
      );
    }
    inFlight++;

    // Do not leak user cookies or untrusted forwarded headers to the AI service.
    const headers = {};
    for (const key of ["content-type", "content-length", "accept", "user-agent"]) {
      if (req.headers[key] != null) headers[key] = req.headers[key];
    }
    headers.host = target.host;
    // The upstream gets a trusted local identity rather than client-provided forwarding headers.
    headers["x-poseximi-gateway"] = "node";
    const incoming = new URL(req.url || "/", "http://localhost");
    const forwardPath = `${basePath}${pathname}${incoming.search}`;
    let settled = false;
    let proxyReq;
    const finish = () => {
      if (!settled) { settled = true; inFlight--; }
    };
    try {
      proxyReq = transport.request({
        hostname: target.hostname,
        port: target.port || (target.protocol === "https:" ? 443 : 80),
        method: req.method,
        path: forwardPath,
        headers,
        timeout: PROXY_TIMEOUT_MS,
      }, (proxyRes) => {
        const responseHeaders = {};
        for (const [name, value] of Object.entries(proxyRes.headers)) {
          if (!HOP_BY_HOP.has(name) && name !== "set-cookie" && name !== "server") responseHeaders[name] = value;
        }
        responseHeaders["cache-control"] = "no-store";
        if (!res.headersSent) res.writeHead(proxyRes.statusCode || 502, responseHeaders);
        proxyRes.pipe(res);
        proxyRes.once("end", finish);
        proxyRes.once("error", finish);
      });
      let bytes = 0;
      let rejected = false;
      req.on("data", (chunk) => {
        bytes += chunk.length;
        if (bytes > maxBodyBytes && !rejected) {
          rejected = true;
          req.unpipe(proxyReq);
          proxyReq.destroy();
          jsonError(res, 413, "Ảnh gửi lên quá lớn (tối đa 32 MB mỗi yêu cầu).");
          req.resume();
          finish();
        }
      });
      proxyReq.on("timeout", () => proxyReq.destroy(new Error("AI timeout")));
      proxyReq.on("error", (error) => {
        if (!rejected) {
          console.error("AI proxy connection error:", error.code || error.message);
          jsonError(res, error.message === "AI timeout" ? 504 : 502,
            "Dịch vụ AI chưa sẵn sàng. Vui lòng thử lại sau.", {}, { code: "AI_BACKEND_UNAVAILABLE" });
        }
        finish();
      });
      req.on("aborted", () => { proxyReq.destroy(); finish(); });
      res.on("close", () => { if (!res.writableEnded) proxyReq.destroy(); finish(); });
      req.pipe(proxyReq);
    } catch (error) {
      finish();
      console.error("AI proxy error:", error.message);
      jsonError(res, 502, "Không thể kết nối dịch vụ AI.", {}, { code: "AI_BACKEND_UNAVAILABLE" });
    }
  };
}
