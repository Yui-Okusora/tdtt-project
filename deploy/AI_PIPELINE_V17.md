# PoseXimi v17: deploy Stage-0 validation, similarity image budget & router-aware admission

This release is a code update of the PoseXimi v16 Node/FastAPI stack, **not** a change to the router's `--batch-size` or llama.cpp models.

## Changes

1. **Similarity Stage-3:** `js/services/ai.js` reduces each upload payload image to JPEG (max edge 512 px, quality 0.85) **without changing the photo stored in the library**. `backend/ai/pose_pipeline_plugin.py` resizes *both* D1-Omni inputs to max edge 512 px at JPEG quality 85; on a model context/token overflow response it retries once at 128 px, still at quality 85. Neither a pixel cap nor an HTTP success is proof of an exact token count: verify actual inference with the running d1-omni model. `SIMILARITY_MODEL_MAX_EDGE` is configurable up to 512; restart the Python process after changing it.
2. **Stage-0 validation:** there is **no demo scenario bypass**. Each uploaded background and group photo triggers a real `POST /api/v1/validate-upload`. The backend normalizes each image to JPEG (max edge 384 px, quality 80). A group's request carries `people_count=1..4`. The System-1 model must explicitly approve the background as empty, and the group as having exactly the selected number of people and all heads/feet visible. Missing/ambiguous AI answers are rejected. These are model-based assessments, **not deterministic computer-vision guarantees**.
3. **Frontend state:** the validated status belongs to the exact uploaded data URL and selected people count; changing photo or count invalidates that result. An old response is ignored/aborted. An AI outage is shown separately with **Thử kiểm tra lại**, instead of claiming that the uploaded photograph is intrinsically invalid. `Gợi ý tư thế` stays disabled until both checks pass. Changing style does not rerun image validation.
4. **Router-aware readiness:** FastAPI does not switch GPU groups on startup or after previews. Before a SYS1 or VLM inference it checks the router's read-only model list and coalesces any needed model load per model. Preview completion leaves the SD group active until actual LLM work is requested, avoiding speculative SD-to-LLM switching. `/api/v1/health` reports on-demand readiness and per-model state.
5. **Concurrent admission:** Node admits up to `AI_MAX_CONCURRENT` requests (default 34) so requests reach the improved router's bounded queue instead of being rejected at the old default of three. Router `503` and `Retry-After` responses are preserved and shown as retryable busy errors. Keep the Node limit aligned with `GPU_MAX_PENDING_REQUESTS` plus active slots.

Run the Python AI service with one Uvicorn worker (the supplied systemd unit uses the default of one). The async app still serves many concurrent users; the single worker keeps its model-readiness single-flight locks process-wide. Do not raise Uvicorn worker count without adding cross-process load coordination.

## Upgrade an existing PM2 deployment

Back up the existing project and database first; do not overwrite `.env` or local data.

```bash
cd ~/PoseXimi_v16
# After unpacking the UPDATE zip into this directory:
rm -f js/services/input-photo-demo.js js/config/upload-demo-scenario.js \
  css/upload-demo-v14.css tests/v14-demo-upload.mjs tests/v15-demo-config.mjs
npm ci
npm run check
npm test
pm2 restart poseximi --update-env
pm2 restart poseximi-ai --update-env
pm2 save
```

If the Python AI service is managed by systemd instead of PM2, restart **that** service. PM2 `online` is not a substitute for HTTP/model health. Python dependencies must match `backend/ai/requirements.txt`; Node dependencies remain installed through npm.

## Recommended `.env` (no secrets here)

```dotenv
SIMILARITY_MODEL_MAX_EDGE=512
SIMILARITY_RETRY_MAX_EDGE=128
ROUTER_URL=http://10.0.40.2:8000
# If router admin auth is enabled, also set ROUTER_ADMIN_TOKEN to the same secret.
```

`ROUTER_URL` above is an example matching the supplied server logs. Use your actual router address. The AI service reads `.env` at Python process start; restart `poseximi-ai` after changes.

## Verify actual AI and preload

```bash
curl -s http://127.0.0.1:8001/api/v1/health | python3 -m json.tool
pm2 logs poseximi-ai --lines 60 --nostream
bash deploy/check_ai_v17.sh /path/bg.jpg /path/group.jpg 2
```

The last command sends **real** images to the Python backend, not a JavaScript simulation. If any `valid:false`, the AI responded and rejected the image. Use clearly positive/negative samples; assess false positives/negatives as the model may make mistakes, particularly with small subjects.

In Chrome Network → Fetch/XHR, upload a background and a group image. You should see **two** `POST /api/v1/validate-upload` requests, with `people_count` on the group request; clicking `Gợi ý tư thế` should then trigger `POST /api/v1/pose-candidates` only when both pass.

After `/api/v1/preview`, the router should remain on the SD group until the next SYS1/VLM request needs LLM inference. Check `/api/v1/health` for on-demand model readiness, then capture and check that `/api/v1/similarity` responds with `similarity_score` and `timings_sec.image_edge_used`, `timings_sec.preload_wait`, `timings_sec.retried_at_smaller_size`. **Image token count is not available without the real model/router**; monitor router logs for `input ... tokens` and tune edges if necessary.

If your PWA still uses old scripts, update its service worker in Chrome Application → Service Workers; do not clear site data unless you have backed up offline photos.

## Deployment limitations

- Stage-0 checks are model judgments. A 384px resized image may not reliably detect four full bodies when people are small; evaluate accuracy on your actual sample photos. Missing answers fail closed.
- Readiness checks and model loading are router-mediated, but another process can still unload the model between readiness and inference. Confirm VRAM/model availability and queue behavior in router logs under load.
- Stage-1 currently performs its own scene validity pass. For strict server-side enforcement against modified browser clients, introduce server-signed image-validation attestations tied to image hashes, or validate again server-side when generating pose candidates.
- Nginx and Node request limits are unchanged; continue using your configured Nginx client_max_body_size and Node 32 MB cap.
