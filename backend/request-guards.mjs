/** Same-origin checks for APIs served behind the same HTTPS hostname as the UI. */
export function sameOrigin(req, expectedOrigin = process.env.APP_ORIGIN) {
  const site = String(req.headers["sec-fetch-site"] || "").toLowerCase();
  if (site === "cross-site" || site === "same-site") return false;
  const origin = req.headers.origin;
  // Node/CLI clients often omit Origin. Browsers normally send it for POST.
  if (!origin) return true;
  try {
    const expected = expectedOrigin
      ? new URL(expectedOrigin).origin
      : new URL(`http://${req.headers.host}`).origin;
    return new URL(origin).origin === expected;
  } catch { return false; }
}

/** Explicit HTTP method contract for every public endpoint. */
export const AI_METHODS = Object.freeze({
  "/api/v1/health": "GET",
  "/api/v1/benchmarks": "GET",
  "/api/v1/validate-upload": "POST",
  "/api/v1/pose-candidates": "POST",
  "/api/v1/preview": "POST",
  "/api/v1/similarity": "POST",
  "/api/v1/pose-skeleton": "POST",
  "/api/v1/validate-skeleton": "POST",
});

export function jsonError(res, status, message, headers = {}, fields = {}) {
  if (res.headersSent || res.writableEnded) return;
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    ...headers,
  });
  res.end(JSON.stringify({ message, ...fields }));
}
