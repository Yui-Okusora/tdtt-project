# PoseXimi v16 — code/security integration audit

**Baseline:** user-uploaded `tdtt-project-khoapham0112.zip`, npm package version 2.3.0.  
**Release:** `PoseXimi_v16_Debian_NPM`, package version 2.4.0.  
**Environment actually tested:** Node 22.16, Linux container, mock HTTP/SMTP/PostgreSQL responses for automated tests. No live PostgreSQL, SMTP inbox, inference model/router or browser-to-localhost access in this environment.

## Changes made

1. `js/app.js`: added `async` to the function calling `await validateSingleImage`; formerly it prevented module parsing and blocked the login UI. Logout now refuses to claim success after a failed server logout. Signed-in state retains the backend's stable user UUID.
2. `js/services/auth.js`: explicit `POST` for login/register/logout/verify/reset/forgot/resend; explicit `GET` only for `/me`; never send credentials through query parameters.
3. `backend/request-guards.mjs`: shared cross-origin checks (Origin and Fetch Metadata), explicit AI method allowlist; JSON errors.
4. `backend/http-app.mjs`: centralized static handling and method checks; reject query strings on APIs, disallow `.env` and backend source disclosure, deny symlink escapes; default security headers and a restrictive but compatible CSP; `/healthz` and `/readyz`.
5. `backend/server.mjs`: startup guards for production HTTPS origin, loopback binding, session-protected AI requests in production, connection timeouts, graceful termination.
6. `backend/ai-proxy.mjs`: `GET` only for health; upload, recommendations, preview and similarity must use `POST multipart/form-data`; 32 MB request limit, concurrency cap, same-origin filtering, optional auth (on by default in production), no cookie forwarding, controlled upstream errors without internal target URLs.
7. `js/components/CameraScreen.js`: fixed a malformed closing `</span>` and restored visible upload-from-device action as an alternative to using the camera.
8. `sw.js`: removed a sparse element from `APP_FILES` (could make `caches.addAll()` fail), updated cache version, and retained exclusion of `/api/` from offline cache.
9. `js/services/input-photo-demo.js`: only a real positive AI verdict allows the normal technical validation workflow to proceed. File extension/size alone is not a content-validation pass. Presenter demo modes still intentionally return preselected pass/fail and **are not AI**.
10. `js/services/storage.js`: offline galleries use account-specific IndexedDB and localStorage keys. Deletion tombstones prevent failed IndexedDB deletions from making images reappear; regression tests cover separate owner scopes. Legacy unscoped albums are left untouched but not exposed across accounts.
11. `tests/`: fixed an outdated auth test's clock (previously always expired mock sessions), replaced stale carousel/style expectations, added gateway security and API-method tests, added source/import graph validation, repaired precache test to check actual double-quoted JS array.
12. `deploy/`: production systemd service, optional Python service, Debian-compatible Nginx examples and deployment verifier.

## HTTP method contract

| Method | Route | Purpose |
| --- | --- | --- |
| POST JSON | `/api/auth/register` | Register (body only, never query) |
| POST JSON | `/api/auth/login` | Verify username/email and password |
| POST JSON | `/api/auth/logout` | Delete server-side session |
| POST JSON | `/api/auth/verify-email` | Consume email OTP |
| POST JSON | `/api/auth/resend-verification` | Request new email OTP |
| POST JSON | `/api/auth/forgot-password` | Request reset OTP |
| POST JSON | `/api/auth/reset-password` | Change password using OTP |
| GET | `/api/auth/me` | Read current session; no password is sent |
| GET | `/api/v1/health` | AI health |
| POST multipart | `/api/v1/validate-upload` | AI validate image |
| POST multipart | `/api/v1/pose-candidates` | Generate pose suggestions |
| POST multipart | `/api/v1/preview` | Composite preview |
| POST multipart | `/api/v1/similarity` | Image similarity |
| GET / HEAD | `/healthz`, `/readyz` | Node health / database readiness |
| GET / HEAD | Static frontend paths | PWA documents and assets |

Other methods return 405 (or 404 for unknown resources). Any `/api/*?password=...` query returns 400, even before method dispatch.

## Test results

- `npm test`: **9/9** backend/API HTTP tests + **16** component checks + **100** service worker resource checks passed.
- `npm run check`: **60** JavaScript files syntax checked, relative imports validated.
- `node tests/v10-storage-test.mjs`: account-scoped offline gallery fallback passed.
- `python -m py_compile backend/ai/pose_pipeline_plugin.py`: syntax check passed.
- `npm ci --offline` **could not finish** in this environment: npm cache lacks `xtend-4.0.2.tgz`. Debian machine with internet must run `npm ci` to fetch lockfile-pinned packages. There was no live npm vulnerability audit; run `npm audit --omit=dev` when connected.
- Browser E2E: Chromium was blocked from accessing localhost by this execution environment (`ERR_BLOCKED_BY_ADMINISTRATOR`). Manual mobile/camera/real login tests are required.

## Remaining release blockers / architectural limitations

- **Real AI inference cannot be guaranteed** without the Python FastAPI service, pgvector pose retrieval data and external model router/models. Node proxy correctly returns an error if unavailable; the frontend can use local templates.
- **User photos are still in device-local IndexedDB, not persisted via the `user_images` PostgreSQL table.** Local account scoping prevents ordinary UI cross-account mixing, but does **not** encrypt at-rest browser data or enforce server-side authorization. Build authenticated CRUD and object storage before promising cloud/private multi-device galleries.
- In-memory IP throttling is per Node process, not a distributed anti-brute-force system. Add Nginx rate limiting, a shared distributed limiter and monitoring before a highly exposed/high-traffic launch.
- SMTP delivery, live PostgreSQL migrations, TLS certificates and account verification must be validated with real infrastructure; these were not available to the test environment.
- `npm audit` and external dependency updates require internet access. Font/CDN resources are third-party and may be unavailable offline; local SVG icons remain available.
- The upload-validation scenario configured for demos may bypass actual image-content validation by design. Use the `technical` scenario and working AI service in production, and **never present demo verdicts as actual analysis**.

Security is not a one-time guarantee. Before public deployment run automated tests in CI, browser E2E, a real auth/upload demo on HTTPS, dependency audits and an independent security review.
