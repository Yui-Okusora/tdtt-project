# PoseXimi v17: deploy Stage-0 real AI validation, similarity image budget & warmup

This release is a code update of the PoseXimi v16 Node/FastAPI stack, **not** a change to the router's `--batch-size` or llama.cpp models.

## Changes

1. **Similarity Stage-3:** `js/services/ai.js` reduces upload payload images to JPEG (max edge 768 px, quality 0.76) **without changing the photo stored in the library**. `backend/ai/pose_pipeline_plugin.py` always resizes *both* D1-Omni inputs to max edge 192 px; on a model context/token overflow response it retries once at 128 px. Neither a pixel cap nor an HTTP success is proof of an exact token count: verify actual inference with the running d1-omni model. If needed, set `SIMILARITY_MODEL_MAX_EDGE=160`, `SIMILARITY_RETRY_MAX_EDGE=96` and restart the Python process.
2. **Stage-0 validation:** there is **no demo scenario bypass**. Each uploaded background and group photo triggers a real `POST /api/v1/validate-upload`. A group's request carries `people_count=1..4`. The System-1 model must explicitly approve the background as empty, and the group as having exactly the selected number of people and all heads/feet visible. Missing/ambiguous AI answers are rejected. These are model-based assessments, **not deterministic computer-vision guarantees**.
3. **Frontend state:** the validated status belongs to the exact uploaded data URL and selected people count; changing photo or count invalidates that result. An old response is ignored/aborted. An AI outage is shown separately with **Thử kiểm tra lại**, instead of claiming that the uploaded photograph is intrinsically invalid. `Gợi ý tư thế` stays disabled until both checks pass. Changing style does not rerun image validation.
4. **Preload:** FastAPI schedules SYS1+VLM preload at startup, and schedules a new preload **after** `/v1/images/edits` completes. Stage-0 and Stage-3 requests await the currently scheduled warmup, avoiding a preload race. `/api/v1/health` now includes `model_warmup` with `idle|warming|ready|partial|failed` and last completion timestamp. Partial means SYS1 loaded but optional VLM preload failed.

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
REWARM_AFTER_GEN=true
SIMILARITY_MODEL_MAX_EDGE=192
SIMILARITY_RETRY_MAX_EDGE=128
ROUTER_URL=http://10.0.40.2:8000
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

After `/api/v1/preview`, inspect AI health (`model_warmup.status`) until `ready` or `partial`, then capture and check that `/api/v1/similarity` responds with `similarity_score` and `timings_sec.image_edge_used`, `timings_sec.preload_wait`, `timings_sec.retried_at_smaller_size`. **Image token count is not available without the real model/router**; monitor router logs for `input ... tokens` and tune edges if necessary.

If your PWA still uses old scripts, update its service worker in Chrome Application → Service Workers; do not clear site data unless you have backed up offline photos.

## Deployment limitations

- Stage-0 checks are model judgments. A 224px resized image may not reliably detect four full bodies when people are small; evaluate accuracy on your actual sample photos. Missing answers fail closed.
- Router model preloading is best-effort; another process can unload the model after preload. Concurrent image generations can still create resource contention. Confirm VRAM/model availability in router logs under load.
- Stage-1 currently performs its own scene validity pass. For strict server-side enforcement against modified browser clients, introduce server-signed image-validation attestations tied to image hashes, or validate again server-side when generating pose candidates.
- Nginx and Node request limits are unchanged; continue using your configured Nginx client_max_body_size and Node 32 MB cap.
