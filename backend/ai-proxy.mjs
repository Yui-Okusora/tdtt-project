import http from "node:http";
import https from "node:https";

const DEFAULT_AI_URL = "http://127.0.0.1:8001";
const PROXY_TIMEOUT_MS = 900_000; // 15 minutes (matches diffusion image edits timeout)

function sendJsonError(res, status, message, extra = {}) {
  if (res.headersSent) return;
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
  });
  res.end(JSON.stringify({ message, ...extra }));
}

/**
 * Streams /api/v1/* requests (including multipart/form-data image uploads)
 * directly to the Python FastAPI AI backend (`pose_pipeline_plugin.py`).
 */
export function createAiProxy({ aiBaseUrl = process.env.AI_BACKEND_URL || DEFAULT_AI_URL } = {}) {
  const target = new URL(aiBaseUrl);
  const transport = target.protocol === "https:" ? https : http;
  const basePath = target.pathname.replace(/\/$/, "");

  return function handleAiProxy(req, res) {
    const incomingUrl = req.url || "/api/v1";
    const forwardPath = `${basePath}${incomingUrl.startsWith("/") ? incomingUrl : `/${incomingUrl}`}`;

    const headers = { ...req.headers };
    headers.host = target.host;
    headers["x-forwarded-host"] = req.headers.host || "";
    headers["x-forwarded-proto"] = "http";

    const proxyReq = transport.request(
      {
        protocol: target.protocol,
        hostname: target.hostname,
        port: target.port || (target.protocol === "https:" ? 443 : 80),
        method: req.method,
        path: forwardPath,
        headers,
        timeout: PROXY_TIMEOUT_MS,
      },
      (proxyRes) => {
        const resHeaders = { ...proxyRes.headers };
        resHeaders["cache-control"] = "no-store";
        res.writeHead(proxyRes.statusCode || 502, resHeaders);
        proxyRes.pipe(res);
      },
    );

    proxyReq.on("timeout", () => {
      proxyReq.destroy(new Error("AI backend request timed out."));
    });

    proxyReq.on("error", (err) => {
      console.error("[AI Proxy Error]", err.message);
      sendJsonError(
        res,
        502,
        "Không thể kết nối tới dịch vụ AI backend. Hãy kiểm tra server Python FastAPI (AI_BACKEND_URL).",
        { code: "AI_BACKEND_UNAVAILABLE", target: aiBaseUrl },
      );
    });

    req.on("aborted", () => {
      proxyReq.destroy();
    });

    req.pipe(proxyReq);
  };
}
