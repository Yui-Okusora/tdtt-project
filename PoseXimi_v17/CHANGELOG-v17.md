# PoseXimi v17 — Real AI upload checks / D1 token-safe similarity / preload lifecycle

- No demo shortcuts: removed `UPLOAD_DEMO_SCENARIO`, `decodeDemoImage`, scenario-only upload tests, and UI text claiming images pass on technical checks.
- Stage-0 System-1 validation runs on each uploaded image immediately, for files and camera input.
- Backend group check asks exactly the selected number of people and full-body visibility; returns invalid if any required model answer is missing, negative or image is unusable.
- When AI is unreachable, the upload tile shows a connection failure and a retry button (not an image-content rejection).
- Independent in-flight state and AbortControllers prevent stale responses and preserve the other image's verified result.
- Stage-3 reduces both images to 192px before the model; retries once at 128px on actual router token overflow. Browser also compresses uploads for bandwidth.
- Warmup starts at Python startup and after preview generation; Stage-0 and Stage-3 await outstanding warmup. Health reports readiness.
- Service worker cache updated to v17. Offline gallery photos remain at original resolution.
- Added tests and Debian validation helper. Does not require PostgreSQL migration.

**Verification limits:** Testing used mocked router responses. Real D1 token usage, image classification accuracy, multi-user concurrency, Nginx HTTPS camera behavior require live-server verification.
