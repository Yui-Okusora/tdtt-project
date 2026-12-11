/**
 * Extract client IP address, trusting proxy headers only when running behind HTTPS reverse proxy.
 */
export function clientIp(req) {
  const trustProxy = process.env.TRUST_HTTPS === "1" || process.env.APP_ORIGIN?.startsWith("https://");
  if (trustProxy) {
    const realIp = String(req?.headers?.["x-real-ip"] || "").trim();
    if (realIp) return realIp.slice(0, 45);
    const forwarded = String(req?.headers?.["x-forwarded-for"] || "").split(",")[0].trim();
    if (forwarded) return forwarded.slice(0, 45);
  }
  const remote = String(req?.socket?.remoteAddress || "").trim();
  return remote ? remote.slice(0, 45) : null;
}

/**
 * Append-only, fail-safe security audit logger.
 * Never logs secrets (passwords, OTPs, session tokens, or image payloads) and never throws to callers.
 */
export async function recordAudit(pool, { req, userId = null, action, status, path, meta = {} } = {}) {
  if (!pool?.query || !action) return;
  const cleanPath = String(path || req?.url || "/").split("?")[0].slice(0, 255);
  const ip = clientIp(req);
  const ua = String(req?.headers?.["user-agent"] || "").trim().slice(0, 512) || null;
  try {
    await pool.query(
      `INSERT INTO audit_logs (user_id, action, status, ip_address, user_agent, path, meta)
       VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)`,
      [userId || null, String(action).slice(0, 100), Number(status) || 0, ip, ua, cleanPath, JSON.stringify(meta || {})],
    );
  } catch (error) {
    console.error("Audit log error:", error.message);
  }
}
