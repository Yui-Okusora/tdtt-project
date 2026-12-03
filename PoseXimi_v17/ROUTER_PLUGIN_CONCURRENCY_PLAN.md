# Master Router + PoseXimi AI Plugin Concurrency Plan

**Status:** Router clone and first plugin integration implemented; deployment and GPU/load validation remain outstanding.
**Date:** 2026-12-03  
**Target:** One 16 GB VRAM GPU; llama.cpp and stable-diffusion.cpp GPU groups are mutually exclusive.

## 1. Objective and operating assumptions

Improve multi-user throughput and tail latency without allowing the llama and Stable Diffusion groups to occupy the GPU simultaneously. The master router is the **single authority for GPU-group admission, switching, and lifecycle operations**. The PoseXimi FastAPI plugin submits model work and reports results; it must not independently cause uncoordinated model loads.

The desired behavior is:

1. Requests are admitted into a bounded queue rather than rejected merely because a few HTTP requests are already in flight.
2. Work for the currently active GPU group is efficiently served, while an age/fairness rule bounds how long the other group waits.
3. An SD job submitted asynchronously remains accounted for as GPU work until it reaches a terminal state. Returning HTTP 202 must not release the GPU lease prematurely.
4. LLM model residency limits and inference request slots are separately configured and measured.
5. Queueing, cancellation, overload, and model readiness are visible to the user and operators.

No fixed concurrency value is prescribed here. Values must be measured using the actual GGUFs, vision projector, SD model, quantization, context sizes, SD image sizes, and the 16 GB GPU.

### Implementation status

- `master-router-improved.py` is a separate clone; the original router remains unchanged. It provides bounded group queues, group-yield scheduling, request limits, and explicit busy responses.
- The plugin now checks readiness for the specific SYS1/VLM model on demand, coalesces same-model loads, and does not trigger speculative model loads after previews or at startup.
- The Node proxy default is aligned to the router's default 32 pending requests plus active slots. Router `503`/`Retry-After` information is preserved for the frontend.
- Native SD async jobs, per-user queue fairness, and browser job polling/cancellation remain deferred. No application, router, systemd service, or GPU was run in the development environment.

## 2. Current request topology

| PoseXimi work | Model/backend mapping in `master-router.py` | GPU effect |
|---|---|---|
| Stage-0 upload validation | `d1-omni-2b` → `llama_pair` | `pair` group |
| Candidate scene analysis | `qwen-3.5-9b-vision` → `llama_pair` | `pair` group |
| Pose retrieval/reranking | `bge-m3`, `bge-reranker-v2-m3` → `llama_rag` | CPU backend; should not acquire a GPU lease |
| Stage-2 preview | `/v1/images/edits` → `sd_server` | `sd` group |
| Stage-3 similarity | `d1-omni-2b` → `llama_pair` | `pair` group |

The current master-router backends are `llama_main` (`llama`, request semaphore 1), `llama_pair` (`pair`, semaphore 2), CPU `llama_rag` (semaphore 4), and `sd_server` (`sd`, semaphore 1). The `gpu_group` scheduler makes GPU groups mutually exclusive. These semaphore values are **in-flight backend request slots** in this Python script; they do not independently measure loaded-model count or VRAM use.

The plugin calls `/v1/images/edits` synchronously. The previous implementation scheduled a llama SYS1+VLM warmup after every request; the updated plugin now avoids that speculative switch and checks only the model needed by the next LLM inference.

## 3. Upstream capabilities that should shape the design

### llama.cpp

The current upstream `llama-server` documentation describes multi-user parallel decoding and continuous batching. Relevant controls include `--parallel` (server slots), continuous batching, slots monitoring, and optional metrics. In router mode, `--models-max` limits simultaneously loaded models, `--models-memory-margin` can trigger LRU model eviction to preserve device memory, and `--models-autoload` controls automatic loading. Model presets support per-model settings.

**Plan implication:** use llama.cpp's own model manager for model residency when the deployed binary supports it. Keep master-router responsible for the higher-level `llama`-versus-`sd` GPU-group exclusion. Do not duplicate LLM model LRU/load decisions in systemd scripts and in llama.cpp at the same time.

Before depending on these flags or endpoints, record the deployed `llama-server --version` and `--help`; upstream `master` documentation can be newer than the server binary installed on the host.

### stable-diffusion.cpp

The current upstream server exposes the OpenAI-compatible `/v1/images/edits` route synchronously. Its native `/sdcpp/v1/img_gen` API instead accepts a job asynchronously (`202 Accepted`), reports `queued` / `generating` / terminal status through `/sdcpp/v1/jobs/{id}`, supports cancellation, and exposes a configurable `--max-pending-jobs` limit. Its API also reports queue position and progress.

**Plan implication:** use the native job API for PoseXimi previews only if its request format can preserve the existing three-image edit/composition behavior. Otherwise retain `/v1/images/edits` behind a master-router queue/job wrapper. In either design, the master router must track the SD job for its entire execution; it must not switch to llama merely because the native submission request returned 202.

## 4. Findings to address in the current scripts

### `master-router.py`

1. **`pair` group recognition is incomplete.** `detect_initial_gpu_group()` checks `llama` and `sd` but not the configured `pair` group. On restart it can report the wrong GPU state.
2. **Model discovery can switch groups.** `list_combined_models()` maps any non-`sd` active group to `llama`; with `pair` active it can acquire `llama_main` and cause an unnecessary switch. Discovery/status endpoints should be read-only and must not acquire an inference lease.
3. **There is no explicit queue policy.** `acquire_backend()` waits on an `asyncio.Condition` and backend semaphores. There is no FIFO guarantee, per-group fairness, queue cap, maximum wait, cancellation record, or queue-position API.
4. **Queued semaphore waiters are counted as active GPU work.** `active_gpu_requests` increments before `cfg.sem` is acquired. This can make group switching wait for work that is only waiting for a backend slot and can starve the other group under sustained traffic.
5. **Group-stop failure is ignored.** `_switch_gpu_group()` does not check the result from stopping the old services before starting the target group. On one GPU, a failed stop must block the switch and surface an unhealthy state.
6. **LLM model fallback is unsafe.** Unknown model names silently map to `llama_main`. Unknown/empty model IDs should be rejected or mapped only through an explicit, documented default.
7. **HTTP proxying is memory-heavy.** `proxy_request()` creates an `httpx.AsyncClient` for every call and buffers complete request and response bodies. This adds connection overhead and multiplies memory use under image and generated-output traffic.
8. **Router state is process-local.** `current_gpu_group`, request counters, locks, and semaphores are globals. Run one Uvicorn worker until coordination is moved to a shared scheduler/lock.
9. **Native SD status routes need special treatment.** The current `/sdcpp/{path}` route acquires the SD backend for every request. If native job APIs are used, status/capability/poll/cancel operations must not themselves trigger a GPU-group switch or be counted as active inference. Submission and execution, however, must retain an SD lease until the job actually finishes.

### `PoseXimi_v17/backend/ai/pose_pipeline_plugin.py`

1. **Addressed:** per-model readiness uses an async lock so concurrent calls for one model share a single load; readiness checks are side-effect-free before deciding whether to call the router's load route.
2. **Addressed:** Stage-2 no longer schedules SYS1+VLM preloading after `/v1/images/edits`.
3. **Addressed:** Stage-0 and Stage-3 ensure only SYS1; scene analysis ensures only VLM. They still wait for necessary router switching/model loading, but do not preload unrelated models.
4. The plugin expects a synchronous preview response. Switching to native SD async jobs needs a compatible plugin contract, and likely a browser/API change if the UI should display progress rather than wait on one long request.
5. The plugin remains at the merged-project import path `backend/ai/pose_pipeline_plugin.py`.

### Cross-layer admission

The Node AI proxy has a separate global `AI_MAX_CONCURRENT` cap (default 34) and returns a structured retryable busy response if that cap is reached. It counts HTTP requests, not GPU groups, users, or resident models. The improved router's bounded queue remains the primary GPU admission/fairness authority; align the Node cap with router queue capacity and active slots rather than raising it without bounds.

## 5. Target architecture

### 5.1 One GPU scheduler, separate CPU path

Introduce a router-owned scheduler with:

- Explicit GPU groups (`llama`/`pair` as configured and `sd`) derived from the backend registry, not scattered string checks.
- A bounded FIFO queue per group, with per-user fair sharing if trusted user identity is propagated.
- A single active GPU-group lease and a separate count of actually executing backend calls.
- Backend request-slot semaphores acquired **before** incrementing the running-work count.
- A group lifecycle lock for start/stop/load/unload; lifecycle actions drain active inference first.
- Request deadlines, cancellation, bounded queue length, and clear overload responses.
- CPU backends that remain independent of the GPU lease.

Keep the first version in one process and one Uvicorn worker. If multiple router workers or replicas are later required, move the scheduler state/lease to a shared coordinator before scaling out.

### 5.2 Group scheduling policy

Use group affinity to avoid a service switch for every alternating request, but bound waiting for the other group:

1. If the GPU is idle, select the eligible group with the oldest effective wait (with explicit priorities only where justified).
2. If a group is active, allow compatible work for that group up to backend capacity.
3. When another group is waiting, finish running work, then switch at a configurable group-batch or dwell-time boundary.
4. Increase effective priority with queue age so a busy llama queue cannot indefinitely starve SD, or vice versa.
5. Do not preempt an active generation/inference by stopping its service. Cancellation must be requested through the backend where supported, and the lease remains held until the backend confirms termination.

Do not choose batch size/time values before collecting switch duration and inference-duration data. SD previews are much longer than validation calls, so fairness should be based on both age and elapsed GPU occupancy, not only “N requests per group.”

### 5.3 Separate resident-model limits from request slots

Represent these policies separately in configuration and status:

- `max_resident_models` / memory margin: model residency policy for the active llama.cpp router group.
- `max_inflight_requests`: work slots for the backend, calibrated against llama.cpp parallel slots or SD job execution capacity.
- `max_pending_jobs`: bounded application/router queue capacity.

If the installed llama.cpp build supports router mode, evaluate one llama-server model router for the `pair` model family, using model IDs for `d1-omni-2b` and `qwen-3.5-9b-vision`, presets for model-specific options, and `--models-max` / `--models-memory-margin` for residency. Use `--parallel`, continuous batching, `/slots`, and metrics for inference capacity/monitoring. Keep the master router's outer lease so llama and SD still cannot coexist on the 16 GB GPU.

If the current `llama_pair` service cannot be replaced by native router mode, retain it, but document which model loads it owns and add explicit readiness/residency reporting. Do not run two competing LLM model managers.

### 5.4 SD async jobs and GPU lease lifetime

Preferred path, subject to image-quality/API compatibility testing:

1. PoseXimi submits one native SD job only after the master scheduler has selected the `sd` group.
2. Master-router records the SD job ID as active GPU work and retains the SD group lease until terminal job status.
3. The plugin/UI polls job status and can request cancellation; polling/status calls are control-plane traffic, not GPU inference.
4. The master scheduler does not dispatch another group's GPU work until the SD job is finished/cancelled and the backend is safe to switch.
5. Keep the SD server's own `--max-pending-jobs` as a safety cap. Prefer one authoritative queue (master-router) for cross-group scheduling; avoid placing many SD jobs in a hidden second queue that the master scheduler cannot see.

The current `/v1/images/edits` request uses background, subject, and pose images. Prototype translating those semantics to the native `/sdcpp/v1/img_gen` schema (including init/reference image conditioning and the exact prompt/settings). Compare generated outputs before changing production. If parity is not possible, expose a router/plugin job wrapper around the synchronous edits endpoint, and retain the group lease while that request executes.

## 6. Plugin and API integration plan

### Phase A: readiness and warmup ownership

- Replace unconditional post-preview rewarming with scheduler-driven `ensure_model_ready(model_id)` or an equivalent router readiness/load contract.
- Make warmup single-flight per model/group: repeated requests join the existing load operation rather than enqueueing duplicate loads.
- Give warmup lower priority than admitted user inference unless the scheduler is idle and the next required group is known.
- Remove any plugin wait that blocks all Stage-0/Stage-3 requests on an unrelated optional model. Wait for the specific required model and report load/wait timing.
- Preserve fail-closed upload validation and validated-photo/people-count association.

### Phase B: long-running preview jobs

- Add a job contract at the plugin boundary: submit → `202` + opaque job ID → status/progress/result → cancel.
- Bind jobs to the authenticated user via trusted server-side identity, not a browser-supplied header or cookie forwarded to model services.
- Add expiry and cleanup for completed/failed/cancelled jobs and bound queue storage.
- Update the browser to display queued/generating states and poll with backoff; cancel queued work when the user abandons the operation.
- If an end-to-end async contract is too large for the first release, retain synchronous plugin responses but enforce a maximum queue wait shorter than the relevant client/proxy timeout and return a recognizable busy error.

### Phase C: request metadata and cancellation

- Attach a request/job ID and trusted opaque user ID at the Node gateway, then pass them through the plugin to master-router for logs and fair queuing. Never forward session cookies to either model backend.
- Propagate disconnect/cancel to queued work immediately. For active llama/SD work, release the scheduler lease only after the backend confirms completion or cancellation.
- Keep queue/status endpoints accessible without acquiring the GPU group.

## 7. Proxy and resource improvements

- Reuse application-scoped `httpx.AsyncClient` instances with explicit connection limits/timeouts instead of constructing one for each proxied request.
- Stream large multipart uploads and generated responses where the API contract allows; keep upload/output limits. Avoid buffering several large generated base64 responses in router memory simultaneously.
- Add backend health/readiness checks before marking a group active. On a failed stop/start/health check, mark the GPU unavailable and do not route to a possibly conflicting group.
- Reject unknown model IDs instead of silently starting the default GPU backend.
- Keep the router private behind the Node gateway/firewall; protect model load/unload and scheduler administration endpoints.

## 8. Implementation phases

### Phase 0 — Confirm deployed backend capabilities

- Record exact `llama-server` and `sd-server` versions/builds and their command-line help.
- Verify whether llama.cpp router mode, `/models` state, load/unload, `--models-max`, `--models-memory-margin`, `/slots`, and metrics are available in the installed build.
- Verify SD native async job support, queue cap, cancellation behavior, and whether native image generation can reproduce PoseXimi's three-image edit.
- Record baseline model load/switch time, generation time, and peak VRAM for each active group.

### Phase 1 — Correctness/safety in master-router

- Fix registry-driven discovery of all GPU groups, including `pair`.
- Make model listing, health, capabilities, and job-poll endpoints side-effect free.
- Check systemd stop/start return codes and verify the prior group is stopped before marking a switch complete.
- Separate queued, running, and lifecycle-operation counts; fix semaphore/running-counter ordering.
- Add tests for restart detection, group transitions, model-list calls, failures, and the invariant that at most one GPU group is active.

### Phase 2 — Bounded queue and fairness

- Implement per-group bounded queues, deadlines, cancellation, queue position, and an age-aware switch policy.
- Ensure same-group work can use backend-supported concurrency/continuous batching, while an opposite-group queue receives a bounded wait.
- Align Node `AI_MAX_CONCURRENT` with scheduler admission/queue capacity; do not use it as the GPU model-residency control.
- Add per-user fairness only after trusted identity propagation is implemented; initially use a global FIFO/aging policy if necessary.

### Phase 3 — Backend-native model/job management

- If supported, move llama model residency to llama.cpp router mode, configure a tested model cap and device-memory margin, and leave outer llama-vs-SD exclusion in master-router.
- Integrate SD native async jobs with master-router lease tracking; otherwise add a tracked job wrapper around the synchronous edits route.
- Make model load/unload operations scheduler-exclusive and coalesce duplicate model-load requests.

### Phase 4 — Plugin/frontend integration

- Remove/rework automatic post-preview model warmup.
- Add per-model readiness waits and queue-aware errors/timings.
- Add async preview job polling/cancellation if the native SD path is adopted.
- Keep the old synchronous route available behind a feature flag until image parity and cancellation are proven.

### Phase 5 — Load test and tune on the 16 GB GPU

Run mixed workloads with real models and record, at minimum:

- p50/p95 end-to-end latency and queue wait by operation;
- group switch count and switch duration;
- number of loaded models, model-load failures, and peak VRAM;
- active/queued requests, cancellation latency, 503/429 rate, and GPU OOMs;
- llama.cpp slot/metrics data and SD job progress/duration.

Tune model residency, llama parallel slots, SD queue limit, group dwell/batch policy, and Node admission from measurements. Do not increase concurrency simply because the router accepts more requests.

## 9. Test matrix and acceptance criteria

### Automated router tests

- `pair` is detected correctly on startup; active group status is accurate.
- Concurrent same-group work respects configured backend slots.
- Requests for different groups never overlap GPU leases; switches wait for active work.
- A queued request does not count as executing GPU work before acquiring a slot.
- Queue capacity, deadlines, fairness/aging, cancellation, and overload responses behave deterministically.
- Stop/start/health failures do not mark a group active or silently continue to another backend.
- Model discovery and SD job polling do not switch GPU groups.
- Model load/unload cannot race active inference.
- Disconnects cancel queued work and safely release active work only after backend termination.

### Integration/load tests

1. Several users validate images and request candidates concurrently (llama group plus CPU retrieval).
2. A mix of candidate/similarity work and long previews arrives in alternating order.
3. Multiple SD previews queue; verify positions, progress, cancellation, and the configured maximum pending count.
4. A client disconnects during queued and active LLM/SD work.
5. Router restarts while a GPU group is active, then reconstructs actual service state.
6. Deliberately fail a backend stop, start, model load, or health probe; verify safe failure rather than overlapping groups.

### Release acceptance

- No two mutually exclusive GPU groups are active concurrently.
- No accepted SD async job becomes invisible to the master scheduler or releases its GPU lease while still generating.
- Queue length and wait are bounded; users get a clear queued, cancelled, busy, or failed state.
- Under the target mixed-user workload, p95 latency and VRAM stay within thresholds agreed after baseline measurements, with no OOM or starvation.
- PoseXimi preview output remains acceptably equivalent to the existing `/v1/images/edits` pipeline.

## 10. Upstream references

Research performed with SearXNG; primary upstream references checked on 2026-12-03:

- llama.cpp server documentation: <https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md> — router mode/model management options, parallel slots, continuous batching, slots and metrics.
- llama.cpp model preset documentation: <https://github.com/ggml-org/llama.cpp/blob/master/docs/preset.md> — model-specific presets for router mode.
- ggml-org model-management overview: <https://huggingface.co/blog/ggml-org/model-management-in-llamacpp> — router mode, model status, load/unload, LRU behavior. Treat this as explanatory; confirm behavior against the deployed binary.
- stable-diffusion.cpp server documentation: <https://github.com/leejet/stable-diffusion.cpp/blob/master/examples/server/README.md> — server configuration, `--max-pending-jobs`, group/model behavior.
- stable-diffusion.cpp API documentation: <https://github.com/leejet/stable-diffusion.cpp/blob/master/examples/server/api.md> — synchronous OpenAI image-edit route and native asynchronous job endpoints, status, progress, and cancellation.

Upstream `master` may change. Pin/record the actual backend commits or release versions before implementation and verify each option/endpoint with those builds.
