import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { clientIp, recordAudit } from "../backend/audit.mjs";
import { createAiProxy } from "../backend/ai-proxy.mjs";

test("clientIp uses X-Real-IP only when proxy is trusted", () => {
  const prevTrust = process.env.TRUST_HTTPS;
  const prevOrigin = process.env.APP_ORIGIN;
  try {
    delete process.env.TRUST_HTTPS;
    delete process.env.APP_ORIGIN;
    const req = {
      headers: { "x-real-ip": "203.0.113.10", "x-forwarded-for": "198.51.100.2, 127.0.0.1" },
      socket: { remoteAddress: "127.0.0.1" },
    };
    assert.equal(clientIp(req), "127.0.0.1");

    process.env.TRUST_HTTPS = "1";
    assert.equal(clientIp(req), "203.0.113.10");
  } finally {
    if (prevTrust === undefined) delete process.env.TRUST_HTTPS;
    else process.env.TRUST_HTTPS = prevTrust;
    if (prevOrigin === undefined) delete process.env.APP_ORIGIN;
    else process.env.APP_ORIGIN = prevOrigin;
  }
});

test("recordAudit strips query strings and never throws when DB fails", async () => {
  const recorded = [];
  const goodPool = {
    async query(sql, params) {
      recorded.push({ sql, params });
      return { rows: [] };
    },
  };
  await recordAudit(goodPool, {
    req: { url: "/api/auth/login?secret=ignore", headers: { "user-agent": "TestAgent/1.0" }, socket: { remoteAddress: "127.0.0.1" } },
    userId: null,
    action: "auth.login.fail",
    status: 401,
    meta: { reason: "bad_password" },
  });
  assert.equal(recorded.length, 1);
  assert.equal(recorded[0].params[1], "auth.login.fail");
  assert.equal(recorded[0].params[2], 401);
  assert.equal(recorded[0].params[5], "/api/auth/login");

  const brokenPool = {
    async query() {
      throw new Error("DB down");
    },
  };
  await assert.doesNotReject(() => recordAudit(brokenPool, { action: "auth.login.ok", status: 200, path: "/api/auth/login" }));
});

test("AI proxy records audit events for unauthorized and cross-origin requests", async (t) => {
  const events = [];
  const pool = {
    async query(_sql, params) {
      events.push({ action: params[1], status: params[2], path: params[5] });
      return { rows: [] };
    },
  };
  const upstream = http.createServer((_req, res) => res.end("ok"));
  await new Promise((resolve) => upstream.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise((resolve) => upstream.close(resolve)));

  const proxy = createAiProxy({
    aiBaseUrl: `http://127.0.0.1:${upstream.address().port}`,
    pool,
    authorize: async () => false,
  });
  const server = http.createServer((req, res) => proxy(req, res));
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise((resolve) => server.close(resolve)));
  const base = `http://127.0.0.1:${server.address().port}`;

  const unauth = await fetch(`${base}/api/v1/preview`, {
    method: "POST",
    headers: { "content-type": "multipart/form-data; boundary=a" },
    body: "--a--",
  });
  assert.equal(unauth.status, 401);

  const crossOrigin = await fetch(`${base}/api/v1/preview`, {
    method: "POST",
    headers: { "content-type": "multipart/form-data; boundary=a", Origin: "https://evil.example" },
    body: "--a--",
  });
  assert.equal(crossOrigin.status, 403);

  assert.deepEqual(events, [
    { action: "ai.unauthorized", status: 401, path: "/api/v1/preview" },
    { action: "security.origin_blocked", status: 403, path: "/api/v1/preview" },
  ]);
});
