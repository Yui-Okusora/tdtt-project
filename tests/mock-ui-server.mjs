/** Mock only for browser UI integration tests; never use for real deployment. */
import http from "node:http";
import { createRequestHandler } from "../backend/http-app.mjs";
const app = createRequestHandler({
  pool: { query: async () => ({ rows: [{ one: 1 }] }) },
  auth: async (req, res, path) => {
    res.setHeader("Content-Type", "application/json");
    if (path === "/api/auth/me") { res.statusCode = 401; res.end('{"message":"Not signed in"}'); return; }
    if (path === "/api/auth/login") {
      res.end('{"user":{"id":"0fce43e2-7a88-4d0c-b6cf-3aeebebfae98","username":"demo","email":"demo@example.com"}}'); return;
    }
    res.statusCode = 204; res.end();
  },
  ai: async (req, res) => { res.statusCode=503;res.end('{"message":"AI offline in browser smoke test"}'); },
});
http.createServer(app).listen(5711,"127.0.0.1",()=>console.log("MOCK READY"));
