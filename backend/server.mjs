import http from "node:http";
import { createPool } from "./pool.mjs";
import { createMailer } from "./mailer.mjs";
import { createAuthHandler } from "./auth.mjs";
import { createAiProxy } from "./ai-proxy.mjs";
import { createImagesHandler } from "./images.mjs";
import { createRequestHandler } from "./http-app.mjs";
import { hashSessionToken } from "./security.mjs";
import { checkSecrets, HOST, PORT } from "./env.mjs";

checkSecrets();
if (process.env.NODE_ENV === "production" && !process.env.APP_ORIGIN?.startsWith("https://")) {
  throw new Error("Production requires APP_ORIGIN=https://your-domain to secure cookies and origin checks.");
}
const pool = await createPool();
const mail = await createMailer();
const auth = createAuthHandler({ pool, mail, secret: process.env.OTP_SECRET });
const images = createImagesHandler({ pool });
const requireAIAuth = process.env.AI_REQUIRE_AUTH === "1" ||
  (process.env.NODE_ENV === "production" && process.env.AI_REQUIRE_AUTH !== "0");
const ai = createAiProxy({
  pool,
  authorize: async (req, path) => {
    if (path === "/api/v1/health" || !requireAIAuth) return true;
    const session = (req.headers.cookie || "").split(";").map((part) => part.trim())
      .find((part) => part.startsWith("poseximi_session="))?.split("=").slice(1).join("=");
    if (!session || session.length > 200) return false;
    const result = await pool.query(
      `SELECT 1 FROM user_sessions s JOIN users u ON u.user_id=s.user_id
       WHERE s.refresh_token_hash=$1 AND s.expires_at > NOW() AND u.is_verified=TRUE LIMIT 1`,
      [hashSessionToken(session)],
    );
    return result.rows.length > 0;
  },
});
const server = http.createServer(createRequestHandler({ auth, ai, images, pool }));
server.headersTimeout = 15_000;
server.requestTimeout = 120_000;
server.keepAliveTimeout = 5_000;
server.maxRequestsPerSocket = 100;
server.listen(PORT, HOST, () => {
  console.log(`PoseXimi Node gateway listening on http://${HOST}:${PORT}`);
  console.log(`AI auth required: ${requireAIAuth ? "yes" : "no (development / opt-out)"}`);
});
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.once(signal, () => {
    server.close(() => pool.end().finally(() => process.exit(0)));
    server.closeIdleConnections?.();
    setTimeout(() => process.exit(1), 10_000).unref();
  });
}
