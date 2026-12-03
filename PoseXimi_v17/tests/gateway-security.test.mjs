import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { createRequestHandler } from "../backend/http-app.mjs";
import { createAiProxy } from "../backend/ai-proxy.mjs";

async function listen(server) {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return `http://127.0.0.1:${server.address().port}`;
}
async function shutdown(server) {
  server.closeAllConnections?.();
  await new Promise((resolve) => server.close(resolve));
}

test("gateway serves frontend with security headers and health checks", async (t) => {
  const pool = { query: async () => ({ rows: [{ ok: true }] }) };
  const handler = createRequestHandler({ pool, auth: async (req,res) => { res.writeHead(204);res.end(); }, ai: async () => {} });
  const server = http.createServer(handler);
  const base = await listen(server);
  t.after(() => shutdown(server));
  const index = await fetch(base + "/index.html");
  assert.equal(index.status, 200);
  assert.match(await index.text(), /PoseXimi/i);
  assert.match(index.headers.get("content-security-policy"), /script-src 'self'/);
  assert.equal(index.headers.get("x-content-type-options"), "nosniff");
  assert.equal((await fetch(base + "/healthz")).status, 200);
  assert.equal((await fetch(base + "/readyz")).status, 200);
  assert.equal((await fetch(base + "/.env")).status, 404);
  assert.equal((await fetch(base + "/backend/auth.mjs")).status, 404);
  assert.equal((await fetch(base + "/index.html", { method: "POST" })).status, 405);
  assert.equal((await fetch(base + "/api/auth/login?password=MustNotGoInURL")).status, 400);
  assert.equal((await fetch(base + "/api/v1/health?token=MustNotGoInURL")).status, 400);
  const sw = await fetch(base + "/sw.js");
  assert.equal(sw.status, 200);
  assert.match(await sw.text(), /poseximi-v17-router-aware-ai/);
});

test("AI proxy enforces methods, upload sizes, CORS, and strips cookies", async (t) => {
  const received = [];
  const upstream = http.createServer(async (req, res) => {
    const chunks=[];
    for await (const c of req) chunks.push(c);
    received.push({ method: req.method, path: req.url, cookie: req.headers.cookie, body: Buffer.concat(chunks) });
    res.writeHead(200, { "Content-Type": "application/json", "Set-Cookie": "upstream=unsafe" });
    res.end(JSON.stringify({ status: "ok" }));
  });
  const up = await listen(upstream);
  t.after(() => shutdown(upstream));
  const proxy = createAiProxy({ aiBaseUrl: up, maxBodyBytes: 64 });
  const server = http.createServer((req,res) => proxy(req,res));
  const base = await listen(server);
  t.after(() => shutdown(server));
  const request = (path, opt) => fetch(base + path, opt);
  let res = await request("/api/v1/health");
  assert.equal(res.status, 200);
  assert.equal(received[0].method, "GET");
  res = await request("/api/v1/health", { method: "POST", headers: { "Content-Type": "multipart/form-data; boundary=a" }, body: "--a--" });
  assert.equal(res.status, 405);
  res = await request("/api/v1/preview?password=abc");
  assert.equal(res.status, 400);
  res = await request("/api/v1/not-whitelisted");
  assert.equal(res.status, 404);
  res = await request("/api/v1/pose-candidates", { method: "POST", headers: {"content-type":"application/json"},body:"{}" });
  assert.equal(res.status, 415);
  res = await request("/api/v1/pose-candidates", { method: "POST", headers: {"content-type":"multipart/form-data; boundary=abc", "Origin":"https://malicious.example"},body:"--abc--" });
  assert.equal(res.status, 403);
  res = await request("/api/v1/pose-candidates", { method: "POST", headers: {"content-type":"multipart/form-data; boundary=abc", "sec-fetch-site":"cross-site"},body:"--abc--" });
  assert.equal(res.status, 403);
  res = await request("/api/v1/pose-candidates", { method: "POST", headers: {"content-type":"multipart/form-data; boundary=abc"},body:"x".repeat(65) });
  assert.equal(res.status, 413);
  res = await request("/api/v1/preview", { method: "POST", headers: {"content-type":"multipart/form-data; boundary=abc", Cookie:"poseximi_session=sensitive"},body:"--abc--" });
  assert.equal(res.status, 200);
  assert.equal(received.at(-1).cookie, undefined);
  assert.equal(res.headers.get("set-cookie"), null);
});

test("AI proxy can enforce authentication before large compute requests", async (t) => {
  let upstreamCalls = 0;
  const upstream = http.createServer((req,res) => { upstreamCalls++; res.end("ok"); });
  const up = await listen(upstream); t.after(() => shutdown(upstream));
  const proxy = createAiProxy({aiBaseUrl:up, authorize:async(req,path)=>path==="/api/v1/health"});
  const gateway = http.createServer((req,res)=>proxy(req,res));
  const base = await listen(gateway); t.after(()=>shutdown(gateway));
  const res = await fetch(`${base}/api/v1/preview`, { method:"POST", headers:{"content-type":"multipart/form-data; boundary=a"}, body:"--a--" });
  assert.equal(res.status,401);
  assert.equal(upstreamCalls,0);
});

test("AI proxy reports bounded admission pressure with a retryable busy code", async (t) => {
  let markStarted;
  let releaseUpstream;
  const upstreamStarted = new Promise((resolve) => { markStarted = resolve; });
  const upstreamGate = new Promise((resolve) => { releaseUpstream = resolve; });
  const upstream = http.createServer(async (_req, res) => {
    markStarted();
    await upstreamGate;
    res.end("ok");
  });
  const up = await listen(upstream);
  t.after(() => shutdown(upstream));
  const proxy = createAiProxy({ aiBaseUrl: up, maxConcurrent: 1 });
  const gateway = http.createServer((req, res) => proxy(req, res));
  const base = await listen(gateway);
  t.after(() => shutdown(gateway));

  const firstRequest = fetch(`${base}/api/v1/health`);
  await upstreamStarted;
  const busy = await fetch(`${base}/api/v1/health`);
  assert.equal(busy.status, 503);
  assert.equal(busy.headers.get("retry-after"), "2");
  assert.equal((await busy.json()).code, "AI_BUSY");

  releaseUpstream();
  assert.equal((await firstRequest).status, 200);
});
