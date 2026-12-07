"""Improved router clone with persistent default startup & selective temp-model lifecycle.

Scheduler state is process-local: run one Uvicorn worker. Keep this service
private; if ROUTER_ADMIN_TOKEN is set, admin callers must send
X-Router-Admin-Token. Native asynchronous Stable Diffusion jobs are rejected
until their GPU lifetime is tracked.
"""

import asyncio
import hmac
import json
import os
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import httpx
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import JSONResponse


# ================= BACKEND & MODEL REGISTRIES =================
@dataclass
class BackendConfig:
    url: str
    service: str
    gpu_group: str | None  # None means always-on CPU; GPU groups are mutually exclusive.
    max_concurrency: int = 1
    default_startup: bool = False  # Persistent GPU group: boots on startup & bypasses idle unload.
    health_endpoints: tuple[str, ...] = ("/health", "/v1/models")
    startup_timeout: int = 90
    request_timeout: float = 300.0
    sem: asyncio.Semaphore = field(init=False)
    boot_lock: asyncio.Lock = field(init=False)

    def __post_init__(self):
        self.sem = asyncio.Semaphore(self.max_concurrency)
        self.boot_lock = asyncio.Lock()


BACKENDS: dict[str, BackendConfig] = {
    "llama_main": BackendConfig(
        url="http://127.0.0.1:8080",
        service="llama-server",
        gpu_group="llama",
        max_concurrency=1,
        request_timeout=300.0,
    ),
    "llama_rag": BackendConfig(
        url="http://127.0.0.1:8082",
        service="llama-rag",
        gpu_group=None,  # CPU-only always-on backend
        max_concurrency=4,
        request_timeout=180.0,
    ),
    "llama_pair": BackendConfig(
        url="http://127.0.0.1:8084",
        service="llama-pair",
        gpu_group="pair",
        max_concurrency=2,
        default_startup=True,
        request_timeout=300.0,
    ),
    "sd_server": BackendConfig(
        url="http://127.0.0.1:8083",
        service="sd-server",
        gpu_group="pair",  # Shares the persistent 'pair' GPU group with llama-pair
        max_concurrency=1,
        default_startup=True,
        health_endpoints=("/health", "/v1/models", "/sdapi/v1/sd-models"),
        startup_timeout=300,
        request_timeout=900.0,
    ),
}


@dataclass(frozen=True)
class ModelConfig:
    backend_id: str
    default_startup: bool = False


# Omitted model names use the explicit default; unknown names are rejected rather
# than silently routed to a different GPU model. Persistent default_startup models
# bypass idle auto-unload, while temporary models are selectively unloaded and
# defaults auto-restored once temporary queues drain.
MODELS: dict[str, ModelConfig] = {
    # CPU retrieval & reranking models (port 8082)
    "bge-m3": ModelConfig("llama_rag", default_startup=True),
    "bge-reranker-v2-m3": ModelConfig("llama_rag", default_startup=True),

    # Pair GPU group (port 8084 — co-resident with sd-server on port 8083)
    "d1-omni-2b": ModelConfig("llama_pair"),
    "d1-omni-600m": ModelConfig("llama_pair", default_startup=True),
    "d1-2b": ModelConfig("llama_pair"),
    "qwen-3.5-0.8b-vision": ModelConfig("llama_pair", default_startup=True),
    "qwen-3.5-9b-vision": ModelConfig("llama_pair"),

    # Main GPU group (port 8080 — Gemma 4, Qwen 3.5/3.6/3.8, Inkling 2 Mini)
    "gemma-4-e2b": ModelConfig("llama_main"),
    "gemma-4-e4b": ModelConfig("llama_main"),
    "gemma-4-12b": ModelConfig("llama_main"),
    "gemma-4-12b-coder": ModelConfig("llama_main"),
    "gemma-4-12b-vision": ModelConfig("llama_main"),
    "qwen-3.5-0.8b": ModelConfig("llama_main"),
    "qwen-3.5-2b": ModelConfig("llama_main"),
    "qwen-3.5-4b": ModelConfig("llama_main"),
    "qwen-3.5-9b": ModelConfig("llama_main"),
    "inkling-2-mini-iq2-xxs": ModelConfig("llama_main"),
    "inkling-2-mini-iq3-xxs": ModelConfig("llama_main"),
    "inkling-2-mini-q2-k-xl": ModelConfig("llama_main"),
    "qwen-3.6-27b": ModelConfig("llama_main"),
    "qwen-3.6-27b-mtp": ModelConfig("llama_main"),
    "qwen-3.6-27b-vision": ModelConfig("llama_main"),
    "qwen-3.8-27b": ModelConfig("llama_main"),
    "qwen-3.8-27b-mtp": ModelConfig("llama_main"),
    "qwen-3.8-27b-vision": ModelConfig("llama_main"),
}

DEFAULT_LLAMA_BACKEND = "llama_main"
SD_BACKEND = "sd_server"

# Idle watchdog applies only to non-persistent temporary GPU groups (0 = disabled)
IDLE_TIMEOUT_MINUTES = float(os.getenv("GPU_IDLE_TIMEOUT_MINUTES", "15"))
IDLE_TIMEOUT_SECONDS = IDLE_TIMEOUT_MINUTES * 60.0
IDLE_CHECK_INTERVAL_SECONDS = 15.0

# Settle window before selectively unloading temp models & restoring defaults
DEFAULT_RESTORE_DELAY_SECONDS = float(os.getenv("GPU_DEFAULT_RESTORE_DELAY_SECONDS", "2.0"))

HOP_BY_HOP_HEADERS = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
}


# ================= CONCURRENCY & GPU STATE MANAGEMENT =================
GPU_GROUPS = tuple(dict.fromkeys(cfg.gpu_group for cfg in BACKENDS.values() if cfg.gpu_group))
MAX_PENDING_GPU_REQUESTS = max(1, int(os.getenv("GPU_MAX_PENDING_REQUESTS", "32")))
GPU_QUEUE_TIMEOUT_SECONDS = max(1.0, float(os.getenv("GPU_QUEUE_TIMEOUT_SECONDS", "900")))
MAX_GROUP_BATCH_REQUESTS = max(1, int(os.getenv("GPU_GROUP_MAX_BATCH_REQUESTS", "8")))
MAX_GROUP_DWELL_SECONDS = max(1.0, float(os.getenv("GPU_GROUP_MAX_DWELL_SECONDS", "30")))

current_gpu_group: str | None = None  # A configured group, "unloaded", "switching", or "unhealthy".
active_gpu_requests = 0  # Executing requests only; queued requests are tracked separately.
active_gpu_control_requests = 0
active_requests_by_backend: dict[str, int] = {backend_id: 0 for backend_id in BACKENDS}
loaded_temp_models_by_backend: dict[str, set[str]] = {backend_id: set() for backend_id in BACKENDS}
active_exclusive_requests = 0
pending_switches = 0
admission_paused = False
last_gpu_activity_at = time.monotonic()
group_batch_started_at = time.monotonic()
group_batch_requests = 0
state_condition = asyncio.Condition()
unload_operation_lock = asyncio.Lock()
gpu_queues = {group: deque() for group in GPU_GROUPS}
shared_http_client: httpx.AsyncClient | None = None
lifecycle_tasks: set[asyncio.Task] = set()
restore_task: asyncio.Task | None = None
ROUTER_ADMIN_TOKEN = os.getenv("ROUTER_ADMIN_TOKEN") or None


@dataclass
class GPURequest:
    backend_id: str
    future: asyncio.Future
    enqueued_at: float
    exclusive: bool = False
    granted: bool = False
    released: bool = False


def services_for_gpu_group(group: str) -> list[str]:
    return [cfg.service for cfg in BACKENDS.values() if cfg.gpu_group == group]


def all_gpu_services() -> list[str]:
    return [cfg.service for cfg in BACKENDS.values() if cfg.gpu_group is not None]


def _clear_temp_models_for_group(group: str | None) -> None:
    for bid, cfg in BACKENDS.items():
        if group is None or cfg.gpu_group == group:
            loaded_temp_models_by_backend[bid].clear()


def _record_model_usage(backend_id: str, model_name: str | None) -> None:
    """Tracks temporary (non-default_startup) models so they can be selectively unloaded."""
    if not model_name:
        return
    model_config = MODELS.get(model_name)
    if model_config is not None and not model_config.default_startup:
        loaded_temp_models_by_backend[backend_id].add(model_name)


async def run_systemctl(command: str, *services: str) -> tuple[bool, str]:
    """Executes a systemctl command asynchronously."""
    if not services:
        return True, ""
    cmd = ["systemctl", command, *services]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await proc.communicate()
    except OSError as exc:
        print(f"[Router Error] Could not run {' '.join(cmd)}: {exc}")
        return False, str(exc)
    if proc.returncode != 0:
        err = stdout.decode().strip() or stderr.decode().strip()
        print(f"[Router Error] {' '.join(cmd)} failed: {err}")
        return False, err
    return True, stdout.decode().strip()


async def service_is_active(service: str) -> bool:
    """Returns service state and fails closed if systemd cannot report it."""
    ok, status = await run_systemctl("is-active", service)
    if ok:
        return status.strip() == "active"
    if status.strip() in {"inactive", "failed"}:
        return False
    raise RuntimeError(f"Could not determine whether {service} is active: {status}")


async def detect_initial_gpu_group() -> str:
    """Detects already-running GPU systemd services on router startup."""
    active_groups = set()
    try:
        for group in GPU_GROUPS:
            for service in services_for_gpu_group(group):
                if await service_is_active(service):
                    active_groups.add(group)
    except RuntimeError as exc:
        print(f"[Router Error] Startup GPU detection failed: {exc}")
        return "unhealthy"

    if len(active_groups) > 1:
        print(f"[Router Error] Multiple exclusive GPU groups are active: {sorted(active_groups)}")
        return "unhealthy"
    return next(iter(active_groups), "unloaded")


async def check_health(cfg: BackendConfig) -> bool:
    """Polls backend endpoints until at least one responds with HTTP 200 OK."""
    start = time.time()
    while time.time() - start < cfg.startup_timeout:
        for endpoint in cfg.health_endpoints:
            try:
                client = shared_http_client
                if client is None:
                    async with httpx.AsyncClient() as temporary_client:
                        res = await temporary_client.get(f"{cfg.url}{endpoint}", timeout=2.0)
                else:
                    res = await client.get(f"{cfg.url}{endpoint}", timeout=2.0)
                if res.status_code == 200:
                    return True
            except Exception:
                pass
        await asyncio.sleep(1.0)
    return False


async def ensure_cpu_backend_ready(backend_id: str):
    """Starts an always-on CPU backend (gpu_group=None) lazily if not already healthy."""
    cfg = BACKENDS[backend_id]
    client = shared_http_client
    if client is not None:
        try:
            res = await client.get(f"{cfg.url}/health", timeout=2.0)
            if res.status_code == 200:
                return
        except Exception:
            pass
    else:
        async with httpx.AsyncClient(timeout=2.0) as temporary_client:
            try:
                res = await temporary_client.get(f"{cfg.url}/health")
                if res.status_code == 200:
                    return
            except Exception:
                pass

    async with cfg.boot_lock:
        client = shared_http_client
        if client is None:
            async with httpx.AsyncClient(timeout=2.0) as temporary_client:
                try:
                    res = await temporary_client.get(f"{cfg.url}/health")
                    if res.status_code == 200:
                        return
                except Exception:
                    pass
        else:
            try:
                res = await client.get(f"{cfg.url}/health", timeout=2.0)
                if res.status_code == 200:
                    return
            except Exception:
                pass

        print(f"[Router] Starting CPU backend '{backend_id}' ({cfg.service} -> {cfg.url})...")
        ok, err = await run_systemctl("start", cfg.service)
        if not ok:
            raise HTTPException(status_code=500, detail=f"Failed to start {cfg.service}: {err}")

        if not await check_health(cfg):
            raise HTTPException(status_code=500, detail=f"CPU backend '{backend_id}' health check failed")
        print(f"[Router] CPU backend '{backend_id}' active.")


async def _unload_temp_models_for_backends(backend_ids: set[str]) -> None:
    """Selectively unloads tracked non-default models from the given backends."""
    client = shared_http_client
    if client is None:
        return

    for bid in backend_ids:
        cfg = BACKENDS[bid]
        temp_models = list(loaded_temp_models_by_backend[bid])
        if not temp_models:
            continue
        for model_name in temp_models:
            try:
                res = await client.post(
                    f"{cfg.url}/models/unload",
                    json={"model": model_name},
                    timeout=60.0,
                )
                if res.status_code in (200, 400, 404):
                    print(f"[Router] Selectively unloaded temporary model '{model_name}' from '{bid}'.")
                else:
                    print(
                        f"[Router Warning] Unload for temp model '{model_name}' on '{bid}' "
                        f"returned HTTP {res.status_code}."
                    )
            except httpx.HTTPError as exc:
                print(f"[Router Warning] Failed to unload temp model '{model_name}' on '{bid}': {exc}")
            finally:
                loaded_temp_models_by_backend[bid].discard(model_name)


async def _preload_startup_models_for_backends(backend_ids: set[str]) -> None:
    """Loads registry models marked default_startup=True for the given backends."""
    client = shared_http_client
    if client is None:
        raise RuntimeError("Router HTTP client is not ready")

    for model_name, model_config in MODELS.items():
        if not model_config.default_startup or model_config.backend_id not in backend_ids:
            continue
        cfg = BACKENDS[model_config.backend_id]
        try:
            response = await client.post(
                f"{cfg.url}/models/load",
                json={"model": model_name},
                timeout=cfg.request_timeout,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            print(f"[Router Error] Could not load startup model '{model_name}': {exc}")
            raise RuntimeError(f"Could not load startup model '{model_name}'") from exc
        else:
            print(f"[Router] Startup model '{model_name}' loaded on '{model_config.backend_id}'.")


def _resolve_startup_gpu_group() -> str | None:
    """Returns the single persistent GPU group configured with default_startup=True."""
    startup_gpu_groups = {
        BACKENDS[mc.backend_id].gpu_group
        for mc in MODELS.values()
        if mc.default_startup and BACKENDS[mc.backend_id].gpu_group is not None
    } | {
        cfg.gpu_group
        for cfg in BACKENDS.values()
        if cfg.default_startup and cfg.gpu_group is not None
    }
    if len(startup_gpu_groups) > 1:
        raise RuntimeError(
            f"Conflicting GPU groups marked default_startup=True: {sorted(startup_gpu_groups)}"
        )
    return next(iter(startup_gpu_groups), None)


def _needs_default_restore() -> bool:
    """True when a temporary GPU group is active or temporary models remain loaded on the persistent group."""
    startup_gpu_group = _resolve_startup_gpu_group()
    if startup_gpu_group is None:
        return False
    if current_gpu_group in ("unloaded", "unhealthy", "switching", None):
        return False
    if current_gpu_group != startup_gpu_group:
        return True
    return any(
        loaded_temp_models_by_backend[bid]
        for bid, cfg in BACKENDS.items()
        if cfg.gpu_group == startup_gpu_group
    )


async def load_default_startup_models() -> None:
    """Loads CPU and active/configured persistent GPU backends & models on router boot."""
    global current_gpu_group, group_batch_started_at, group_batch_requests

    cpu_backend_ids = {bid for bid, cfg in BACKENDS.items() if cfg.gpu_group is None}
    await _preload_startup_models_for_backends(cpu_backend_ids)

    startup_gpu_group = _resolve_startup_gpu_group()
    if startup_gpu_group is None:
        return

    if current_gpu_group == "unloaded":
        async with state_condition:
            if current_gpu_group == "unloaded":
                current_gpu_group = "switching"
                try:
                    await _switch_gpu_group(startup_gpu_group)
                    group_batch_started_at = time.monotonic()
                    group_batch_requests = 0
                except Exception as exc:
                    current_gpu_group = "unhealthy"
                    raise RuntimeError(f"Failed to boot startup GPU group '{startup_gpu_group}': {exc}") from exc
                finally:
                    state_condition.notify_all()
    elif current_gpu_group == startup_gpu_group:
        target_backends = [
            (bid, cfg) for bid, cfg in BACKENDS.items() if cfg.gpu_group == startup_gpu_group
        ]
        target_services = [cfg.service for _, cfg in target_backends]
        ok, err = await run_systemctl("start", *target_services)
        if not ok:
            raise RuntimeError(f"Failed to start services for '{startup_gpu_group}': {err}")
        results = await asyncio.gather(*(check_health(cfg) for _, cfg in target_backends))
        if not all(results):
            failed = [bid for (bid, _), healthy in zip(target_backends, results) if not healthy]
            raise RuntimeError(f"Health check failed for startup backends: {failed}")
        await _preload_startup_models_for_backends({bid for bid, _ in target_backends})
    else:
        print(
            f"[Router Warning] GPU group '{current_gpu_group}' is already active; "
            f"skipping startup GPU group '{startup_gpu_group}'."
        )


async def _switch_gpu_group(target_group: str):
    global current_gpu_group
    if current_gpu_group == target_group:
        return
    if target_group not in GPU_GROUPS:
        raise HTTPException(status_code=500, detail=f"Unknown GPU group '{target_group}'")

    other_backends = [
        (bid, cfg)
        for bid, cfg in BACKENDS.items()
        if cfg.gpu_group is not None and cfg.gpu_group != target_group
    ]
    other_services = [cfg.service for _, cfg in other_backends]
    target_backends = [
        (bid, cfg) for bid, cfg in BACKENDS.items() if cfg.gpu_group == target_group
    ]
    if not target_backends:
        raise HTTPException(status_code=500, detail=f"GPU group '{target_group}' has no backends")

    print(f"[Router] Switching GPU group to '{target_group}'...")
    if other_services:
        ok, err = await run_systemctl("stop", *other_services)
        if not ok:
            current_gpu_group = "unhealthy"
            raise HTTPException(status_code=503, detail=f"Failed to stop conflicting GPU services: {err}")
        await asyncio.sleep(1.5)
        try:
            still_active = [svc for svc in other_services if await service_is_active(svc)]
        except RuntimeError as exc:
            current_gpu_group = "unhealthy"
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if still_active:
            current_gpu_group = "unhealthy"
            raise HTTPException(
                status_code=503,
                detail=f"Conflicting GPU services remain active: {still_active}",
            )
        for bid, _ in other_backends:
            loaded_temp_models_by_backend[bid].clear()

    target_services = [cfg.service for _, cfg in target_backends]
    ok, err = await run_systemctl("start", *target_services)
    if not ok:
        current_gpu_group = "unhealthy"
        raise HTTPException(status_code=500, detail=f"Failed to start GPU group '{target_group}': {err}")

    results = await asyncio.gather(*(check_health(cfg) for _, cfg in target_backends))
    if not all(results):
        failed = [bid for (bid, _), healthy in zip(target_backends, results) if not healthy]
        await run_systemctl("stop", *target_services)
        current_gpu_group = "unhealthy"
        raise HTTPException(status_code=500, detail=f"Health check failed for backends: {failed}")

    try:
        await _preload_startup_models_for_backends({bid for bid, _ in target_backends})
    except RuntimeError as exc:
        await run_systemctl("stop", *target_services)
        current_gpu_group = "unhealthy"
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    current_gpu_group = target_group
    print(f"[Router] GPU group '{target_group}' active.")


async def _unload_all_gpu_models(only_if_idle: bool = False) -> bool:
    """Stops GPU services; when only_if_idle=True, persistent default_startup groups bypass unload."""
    global current_gpu_group, pending_switches, admission_paused, group_batch_started_at, group_batch_requests
    startup_gpu_group = _resolve_startup_gpu_group()

    async with state_condition:
        _cancel_scheduled_restore()
        if not only_if_idle:
            admission_paused = True
            _fail_queued_requests(HTTPException(status_code=503, detail="GPU services are being unloaded"))
            try:
                await state_condition.wait_for(lambda: pending_switches == 0)
            except BaseException:
                admission_paused = False
                await _pump_scheduler_locked()
                raise
        if only_if_idle:
            idle_elapsed = time.monotonic() - last_gpu_activity_at
            # Persistent default_startup GPU group bypasses idle auto-unload
            if (
                current_gpu_group in (None, "unloaded")
                or (startup_gpu_group is not None and current_gpu_group == startup_gpu_group)
                or active_gpu_requests > 0
                or _queued_gpu_requests()
                or pending_switches > 0
                or idle_elapsed < IDLE_TIMEOUT_SECONDS
            ):
                return False
        pending_switches += 1
        try:
            await state_condition.wait_for(lambda: active_gpu_requests == 0)
            if only_if_idle:
                idle_elapsed = time.monotonic() - last_gpu_activity_at
                if (
                    current_gpu_group in (None, "unloaded")
                    or (startup_gpu_group is not None and current_gpu_group == startup_gpu_group)
                    or _queued_gpu_requests()
                    or idle_elapsed < IDLE_TIMEOUT_SECONDS
                ):
                    return False
                # Temporary GPU group went idle -> swap back to persistent startup group instead of unloading all
                if startup_gpu_group is not None:
                    print(
                        f"[Router] Temporary GPU group '{current_gpu_group}' idle; "
                        f"restoring persistent group '{startup_gpu_group}'..."
                    )
                    current_gpu_group = "switching"
                    try:
                        await _switch_gpu_group(startup_gpu_group)
                        group_batch_started_at = time.monotonic()
                        group_batch_requests = 0
                    except asyncio.CancelledError:
                        current_gpu_group = "unhealthy"
                        raise
                    except HTTPException:
                        current_gpu_group = "unhealthy"
                        raise
                    return True
                admission_paused = True

            print("[Router] Unloading GPU backends and releasing VRAM...")
            current_gpu_group = "switching"
            try:
                ok, err = await run_systemctl("stop", *all_gpu_services())
                if not ok:
                    raise HTTPException(status_code=503, detail=f"Failed to stop GPU services: {err}")
                await asyncio.sleep(1.5)
                still_active = [svc for svc in all_gpu_services() if await service_is_active(svc)]
                if still_active:
                    raise HTTPException(status_code=503, detail=f"GPU services remain active: {still_active}")
            except asyncio.CancelledError:
                current_gpu_group = "unhealthy"
                raise
            except RuntimeError as exc:
                current_gpu_group = "unhealthy"
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except HTTPException:
                current_gpu_group = "unhealthy"
                raise
            _clear_temp_models_for_group(None)
            current_gpu_group = "unloaded"
            print("[Router] VRAM completely freed.")
            return True
        finally:
            pending_switches -= 1
            admission_paused = False
            await _pump_scheduler_locked()
            state_condition.notify_all()


async def unload_all_gpu_models(only_if_idle: bool = False) -> bool:
    """Serializes idle-watchdog and administrative unload operations."""
    async with unload_operation_lock:
        return await _unload_all_gpu_models(only_if_idle)


async def idle_watchdog_loop():
    """Unloads temporary non-persistent GPU groups after IDLE_TIMEOUT_SECONDS of inactivity."""
    if IDLE_TIMEOUT_SECONDS <= 0:
        print("[Router] Idle VRAM auto-unload disabled.")
        return

    startup_gpu_group = _resolve_startup_gpu_group()
    if startup_gpu_group:
        print(
            f"[Router] Idle auto-unload enabled ({IDLE_TIMEOUT_MINUTES:g} min) for temporary groups; "
            f"persistent group '{startup_gpu_group}' bypasses auto-unload."
        )
    else:
        print(f"[Router] Idle VRAM auto-unload enabled: {IDLE_TIMEOUT_MINUTES:g} min(s).")

    while True:
        await asyncio.sleep(IDLE_CHECK_INTERVAL_SECONDS)
        try:
            if (
                current_gpu_group not in (None, "unloaded", startup_gpu_group)
                and active_gpu_requests == 0
                and _queued_gpu_requests() == 0
                and pending_switches == 0
                and (time.monotonic() - last_gpu_activity_at) >= IDLE_TIMEOUT_SECONDS
            ):
                print(f"[Router] Temporary GPU group idle for >= {IDLE_TIMEOUT_MINUTES:g} min(s); unloading...")
                await unload_all_gpu_models(only_if_idle=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[Router Error] Idle watchdog exception: {exc}")


@asynccontextmanager
async def acquire_backend(backend_id: str, exclusive: bool = False):
    """Queues GPU work fairly, or acquires a CPU backend without a GPU-group lease."""
    global last_gpu_activity_at
    cfg = BACKENDS[backend_id]

    if cfg.gpu_group is None:
        await ensure_cpu_backend_ready(backend_id)
        async with cfg.sem:
            yield cfg
        return

    request_future = asyncio.get_running_loop().create_future()
    queued_request = GPURequest(
        backend_id=backend_id,
        future=request_future,
        enqueued_at=time.monotonic(),
        exclusive=exclusive,
    )
    async with state_condition:
        if current_gpu_group == "unhealthy":
            raise HTTPException(status_code=503, detail="GPU scheduler is unhealthy; operator action required")
        if admission_paused:
            raise HTTPException(status_code=503, detail="GPU admission is paused for model unload")
        if _queued_gpu_requests() >= MAX_PENDING_GPU_REQUESTS:
            raise HTTPException(
                status_code=503,
                detail="GPU request queue is full; retry later",
                headers={"Retry-After": "2"},
            )
        gpu_queues[cfg.gpu_group].append(queued_request)
        last_gpu_activity_at = time.monotonic()
        try:
            await _pump_scheduler_locked()
        except BaseException:
            if request_future.done() and not request_future.cancelled():
                request_future.exception()
            raise

    try:
        await asyncio.wait_for(asyncio.shield(request_future), timeout=GPU_QUEUE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError as exc:
        async with state_condition:
            if queued_request.granted:
                _release_gpu_request(queued_request)
            else:
                _remove_queued_request(queued_request)
            await _pump_scheduler_locked()
        raise HTTPException(
            status_code=503,
            detail="Timed out waiting for GPU capacity; retry later",
            headers={"Retry-After": "2"},
        ) from exc
    except BaseException:
        async with state_condition:
            if queued_request.granted:
                _release_gpu_request(queued_request)
            else:
                _remove_queued_request(queued_request)
            await _pump_scheduler_locked()
        if request_future.done() and not request_future.cancelled():
            request_future.exception()
        raise

    try:
        yield cfg
    finally:
        async with state_condition:
            _release_gpu_request(queued_request)
            last_gpu_activity_at = time.monotonic()
            await _pump_scheduler_locked()
            if active_gpu_requests == 0:
                state_condition.notify_all()


@asynccontextmanager
async def acquire_active_gpu_control(backend_id: str):
    """Leases the currently active group without switching or consuming an inference slot."""
    global active_gpu_requests, active_gpu_control_requests, last_gpu_activity_at
    cfg = BACKENDS[backend_id]
    if cfg.gpu_group is None:
        raise ValueError("Control leases require a GPU backend")
    async with state_condition:
        if current_gpu_group != cfg.gpu_group or pending_switches or admission_paused:
            raise HTTPException(status_code=503, detail="GPU control endpoint is unavailable while its group is inactive")
        _cancel_scheduled_restore()
        active_gpu_requests += 1
        active_gpu_control_requests += 1
    try:
        yield cfg
    finally:
        async with state_condition:
            active_gpu_requests -= 1
            active_gpu_control_requests -= 1
            last_gpu_activity_at = time.monotonic()
            await _pump_scheduler_locked()
            if active_gpu_requests == 0:
                state_condition.notify_all()


def _queued_gpu_requests() -> int:
    return sum(len(queue) for queue in gpu_queues.values())


def _fail_queued_requests(error: HTTPException) -> None:
    for queue in gpu_queues.values():
        while queue:
            request = queue.popleft()
            if not request.future.done():
                request.future.set_exception(error)


def _remove_queued_request(request: GPURequest) -> None:
    queue = gpu_queues[BACKENDS[request.backend_id].gpu_group]
    try:
        queue.remove(request)
    except ValueError:
        pass


def _release_gpu_request(request: GPURequest) -> None:
    global active_gpu_requests, active_exclusive_requests
    if not request.granted or request.released:
        return
    request.released = True
    active_gpu_requests -= 1
    active_requests_by_backend[request.backend_id] -= 1
    if request.exclusive:
        active_exclusive_requests -= 1


def _should_yield_group(group: str) -> bool:
    other_groups_waiting = any(name != group and queue for name, queue in gpu_queues.items())
    if not other_groups_waiting:
        return False
    return (
        group_batch_requests >= MAX_GROUP_BATCH_REQUESTS
        or time.monotonic() - group_batch_started_at >= MAX_GROUP_DWELL_SECONDS
    )


def _select_next_group() -> str | None:
    waiting_groups = [group for group, queue in gpu_queues.items() if queue]
    if not waiting_groups:
        return None
    if current_gpu_group in waiting_groups and not _should_yield_group(current_gpu_group):
        return current_gpu_group
    alternatives = [group for group in waiting_groups if group != current_gpu_group]
    if current_gpu_group in waiting_groups and alternatives:
        return min(alternatives, key=lambda group: gpu_queues[group][0].enqueued_at)
    return min(waiting_groups, key=lambda group: gpu_queues[group][0].enqueued_at)


def _grant_gpu_request(request: GPURequest) -> None:
    global active_gpu_requests, active_exclusive_requests, group_batch_requests
    request.granted = True
    active_gpu_requests += 1
    active_requests_by_backend[request.backend_id] += 1
    group_batch_requests += 1
    if request.exclusive:
        active_exclusive_requests += 1
    request.future.set_result(BACKENDS[request.backend_id])


def _dispatch_group_requests(group: str) -> None:
    queue = gpu_queues[group]
    for request in list(queue):
        if _should_yield_group(group) or active_exclusive_requests:
            break
        if request.exclusive:
            if active_gpu_requests:
                break
            queue.remove(request)
            _grant_gpu_request(request)
            break
        if active_requests_by_backend[request.backend_id] >= BACKENDS[request.backend_id].max_concurrency:
            continue
        queue.remove(request)
        _grant_gpu_request(request)


def _cancel_scheduled_restore() -> None:
    global restore_task
    if restore_task is not None and not restore_task.done():
        restore_task.cancel()
    restore_task = None


async def _restore_defaults_after_delay() -> None:
    """Selectively unloads temporary models/groups and restores persistent defaults after settle delay."""
    global current_gpu_group, pending_switches
    try:
        await asyncio.sleep(DEFAULT_RESTORE_DELAY_SECONDS)
    except asyncio.CancelledError:
        return

    startup_gpu_group = _resolve_startup_gpu_group()
    if startup_gpu_group is None:
        return

    async with state_condition:
        if (
            admission_paused
            or pending_switches
            or active_gpu_requests > 0
            or _queued_gpu_requests() > 0
            or current_gpu_group in ("unloaded", "unhealthy", "switching", None)
        ):
            return

        # Case A: A temporary GPU group (e.g. 'llama') was active -> unload it and switch back to persistent group
        if current_gpu_group != startup_gpu_group:
            pending_switches += 1
            current_gpu_group = "switching"
            task = asyncio.create_task(_complete_gpu_group_switch(startup_gpu_group))
            lifecycle_tasks.add(task)
            task.add_done_callback(lifecycle_tasks.discard)
            return

        # Case B: Already in persistent group, but temporary non-default model(s) were loaded on it
        dirty_backend_ids = [
            bid
            for bid, cfg in BACKENDS.items()
            if cfg.gpu_group == startup_gpu_group and loaded_temp_models_by_backend[bid]
        ]

    for bid in dirty_backend_ids:
        try:
            async with acquire_backend(bid, exclusive=True):
                await _unload_temp_models_for_backends({bid})
                await _preload_startup_models_for_backends({bid})
        except Exception as exc:
            print(f"[Router Warning] Failed selective temp-model cleanup on '{bid}': {exc}")


async def _pump_scheduler_locked() -> None:
    """Dispatches eligible work while the shared state condition is held."""
    global current_gpu_group, pending_switches, restore_task
    if admission_paused or pending_switches or current_gpu_group == "unhealthy" or active_exclusive_requests:
        _cancel_scheduled_restore()
        if current_gpu_group == "unhealthy":
            _fail_queued_requests(HTTPException(status_code=503, detail="GPU scheduler is unhealthy"))
        return

    target_group = _select_next_group()
    if target_group is None:
        if (
            active_gpu_requests == 0
            and _needs_default_restore()
            and (restore_task is None or restore_task.done())
        ):
            restore_task = asyncio.create_task(_restore_defaults_after_delay())
        return

    _cancel_scheduled_restore()

    if active_gpu_requests:
        if target_group != current_gpu_group or _should_yield_group(current_gpu_group):
            return
    elif target_group != current_gpu_group:
        pending_switches += 1
        current_gpu_group = "switching"
        task = asyncio.create_task(_complete_gpu_group_switch(target_group))
        lifecycle_tasks.add(task)
        task.add_done_callback(lifecycle_tasks.discard)
        return

    _dispatch_group_requests(target_group)


async def _complete_gpu_group_switch(target_group: str) -> None:
    """Runs a group transition independently of the initiating request's cancellation."""
    global current_gpu_group, pending_switches, group_batch_started_at, group_batch_requests
    switch_error = None
    try:
        await _switch_gpu_group(target_group)
    except asyncio.CancelledError:
        switch_error = HTTPException(status_code=503, detail="GPU group switch was interrupted")
    except HTTPException as exc:
        switch_error = exc
    except Exception as exc:
        switch_error = HTTPException(status_code=503, detail=f"GPU group switch failed: {exc}")

    async with state_condition:
        pending_switches -= 1
        if switch_error is not None:
            current_gpu_group = "unhealthy"
            _fail_queued_requests(switch_error)
        else:
            group_batch_started_at = time.monotonic()
            group_batch_requests = 0
            await _pump_scheduler_locked()
        state_condition.notify_all()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global current_gpu_group, last_gpu_activity_at, group_batch_started_at, shared_http_client
    shared_http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
    )
    current_gpu_group = await detect_initial_gpu_group()
    if current_gpu_group in GPU_GROUPS:
        group_backends = [cfg for cfg in BACKENDS.values() if cfg.gpu_group == current_gpu_group]
        healthy_backends = await asyncio.gather(*(check_health(cfg) for cfg in group_backends))
        if not all(healthy_backends):
            current_gpu_group = "unhealthy"
            print("[Router Error] Detected GPU services failed startup health checks")
    last_gpu_activity_at = time.monotonic()
    group_batch_started_at = last_gpu_activity_at
    print(f"[Router] Initialized. Detected GPU group: {current_gpu_group}")
    if ROUTER_ADMIN_TOKEN is None:
        print("[Router Warning] ROUTER_ADMIN_TOKEN is unset; keep load/unload routes on a trusted network")

    cpu_tasks = [
        asyncio.create_task(ensure_cpu_backend_ready(bid))
        for bid, cfg in BACKENDS.items()
        if cfg.gpu_group is None
    ]
    watchdog_task = asyncio.create_task(idle_watchdog_loop())
    try:
        await asyncio.gather(*cpu_tasks)
        await load_default_startup_models()
        yield
    finally:
        _cancel_scheduled_restore()
        watchdog_task.cancel()
        for task in cpu_tasks:
            task.cancel()
        await asyncio.gather(watchdog_task, *cpu_tasks, return_exceptions=True)
        while lifecycle_tasks:
            await asyncio.gather(*tuple(lifecycle_tasks), return_exceptions=True)
        await shared_http_client.aclose()
        shared_http_client = None


app = FastAPI(title="Registry-Driven Unified Master Router (Persistent Defaults)", lifespan=lifespan)


# ================= MODEL RESOLUTION & PROXY ENGINE =================
async def resolve_llama_target(request: Request) -> tuple[str, str | None]:
    """Resolves (backend_id, model_name), using DEFAULT_LLAMA_BACKEND only when model is omitted."""
    model_name = await request_model_name(request)
    if model_name is None:
        return DEFAULT_LLAMA_BACKEND, None
    if model_name == "":
        raise HTTPException(status_code=400, detail="Model name cannot be empty")
    model_config = MODELS.get(model_name)
    if model_config is None:
        raise HTTPException(status_code=404, detail=f"Unknown model '{model_name}'")
    return model_config.backend_id, model_name


def is_json_content_type(content_type: str) -> bool:
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or media_type.endswith("+json")


async def request_model_name(request: Request) -> str | None:
    """Reads an optional model name from query parameters or a JSON body."""
    model_name = request.query_params.get("model")
    if model_name is None and request.method in ("POST", "PUT"):
        if not is_json_content_type(request.headers.get("content-type", "")):
            return None
        body = await request.body()
        if body:
            try:
                data = json.loads(body)
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise HTTPException(status_code=400, detail="Request body must be valid JSON")
            if isinstance(data, dict) and "model" in data:
                model_name = data["model"]
                if not isinstance(model_name, str):
                    raise HTTPException(status_code=400, detail="Model name must be a string")
    if model_name is not None and not isinstance(model_name, str):
        raise HTTPException(status_code=400, detail="Model name must be a string")
    return model_name


def filter_headers(headers) -> dict:
    return {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP_HEADERS}


def filter_request_headers(headers) -> dict:
    private_headers = {
        "authorization",
        "cookie",
        "proxy-authorization",
        "x-router-admin-token",
    }
    return {
        key: value
        for key, value in headers.items()
        if key.lower() not in (HOP_BY_HOP_HEADERS | private_headers)
    }


def filter_response_headers(headers) -> dict:
    filtered = filter_headers(headers)
    return {key: value for key, value in filtered.items() if key.lower() != "content-encoding"}


def require_admin_access(request: Request) -> None:
    """Optionally protects model load/unload routes with a router-specific token."""
    if ROUTER_ADMIN_TOKEN is None:
        return
    supplied_token = request.headers.get("x-router-admin-token", "")
    if not hmac.compare_digest(supplied_token, ROUTER_ADMIN_TOKEN):
        raise HTTPException(status_code=401, detail="Router admin token is required")


async def proxy_request(
    cfg: BackendConfig,
    request: Request,
    timeout_override: float | None = None,
    path_override: str | None = None,
) -> Response:
    url = f"{cfg.url}{path_override or request.url.path}"
    if request.url.query:
        url += f"?{request.url.query}"

    body = await request.body()
    headers = filter_request_headers(request.headers)

    client = shared_http_client
    if client is None:
        raise HTTPException(status_code=503, detail="Router HTTP client is not ready")
    try:
        upstream_request = asyncio.create_task(client.request(
            method=request.method,
            url=url,
            headers=headers,
            content=body,
            timeout=timeout_override or cfg.request_timeout,
        ))
        response = await asyncio.shield(upstream_request)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(upstream_request)
        except Exception:
            pass
        raise
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Backend unreachable ({cfg.url}) [{type(exc).__name__}]: {exc}",
        ) from exc

    return Response(
        content=response.content,
        status_code=response.status_code,
        headers=filter_response_headers(response.headers),
    )


# ================= LIFECYCLE ENDPOINTS =================
@app.api_route("/v1/models/unload", methods=["POST"])
@app.api_route("/models/unload", methods=["POST"])
async def handle_manual_unload(request: Request):
    require_admin_access(request)
    body = await request.body()
    if body and not is_json_content_type(request.headers.get("content-type", "")):
        raise HTTPException(status_code=400, detail="Model unload body must be JSON or empty")
    model_name = await request_model_name(request)
    if model_name == "":
        raise HTTPException(status_code=400, detail="Model name cannot be empty")

    # Single-model unload (blocks persistent default_startup models; allows temporary model unload)
    if model_name:
        model_config = MODELS.get(model_name)
        if model_config is None:
            raise HTTPException(status_code=404, detail=f"Unknown model '{model_name}'")
        backend_id = model_config.backend_id
        cfg = BACKENDS[backend_id]
        if model_config.default_startup:
            raise HTTPException(status_code=409, detail=f"Model '{model_name}' is persistent (default_startup=True).")
        if cfg.gpu_group is not None and current_gpu_group != cfg.gpu_group:
            loaded_temp_models_by_backend[backend_id].discard(model_name)
            return {
                "status": "skipped",
                "message": f"Backend '{backend_id}' is not active (current_gpu_group='{current_gpu_group}').",
            }
        async with acquire_backend(backend_id, exclusive=cfg.gpu_group is not None) as active_cfg:
            response = await proxy_request(active_cfg, request, timeout_override=60.0, path_override="/models/unload")
            if response.status_code == 200:
                loaded_temp_models_by_backend[backend_id].discard(model_name)
            return response

    # Empty body -> explicit admin override to unload all GPU services and release 100% VRAM
    await unload_all_gpu_models(only_if_idle=False)
    return {"status": "success", "message": "All GPU backends offloaded from VRAM (CPU backends retained)."}


@app.api_route("/v1/models/load", methods=["POST"])
@app.api_route("/models/load", methods=["POST"])
async def handle_model_load(request: Request):
    require_admin_access(request)
    backend_id, model_name = await resolve_llama_target(request)
    async with acquire_backend(backend_id, exclusive=BACKENDS[backend_id].gpu_group is not None) as cfg:
        _record_model_usage(backend_id, model_name)
        return await proxy_request(cfg, request, timeout_override=180.0, path_override="/models/load")


# ================= STABLE DIFFUSION.CPP ENDPOINTS =================
@app.api_route("/v1/images/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
@app.api_route("/v1/videos/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
@app.api_route("/sdapi/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
@app.api_route("/sdcpp/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def route_sd_all(request: Request):
    path = request.url.path.rstrip("/")
    if request.method == "POST" and path == "/sdcpp/v1/img_gen":
        raise HTTPException(
            status_code=501,
            detail="Native asynchronous SD jobs are disabled until the router can track their GPU lifetime; use /v1/images/edits.",
        )
    if path == "/sdcpp/v1/jobs" or path.startswith("/sdcpp/v1/jobs/"):
        async with acquire_active_gpu_control(SD_BACKEND) as cfg:
            return await proxy_request(cfg, request, timeout_override=30.0)
    async with acquire_backend(SD_BACKEND) as cfg:
        return await proxy_request(cfg, request)


# ================= COMBINED MODEL DISCOVERY =================
@app.get("/models")
@app.get("/v1/models")
async def list_combined_models():
    """Reads model lists without starting or switching a GPU group."""
    client = shared_http_client
    if client is None:
        raise HTTPException(status_code=503, detail="Router HTTP client is not ready")
    active_backends = [
        (bid, cfg)
        for bid, cfg in BACKENDS.items()
        if cfg.gpu_group is None or cfg.gpu_group == current_gpu_group
    ]
    seen = {}
    for _, cfg in active_backends:
        try:
            response = await client.get(f"{cfg.url}/v1/models", timeout=10.0)
            if response.status_code == 200:
                for item in response.json().get("data", []):
                    seen[item["id"]] = item
        except (httpx.RequestError, ValueError, KeyError, TypeError):
            continue
    return JSONResponse({"object": "list", "data": list(seen.values())})


@app.get("/health")
async def router_health():
    """Reports scheduler readiness without triggering model startup or switching."""
    healthy = current_gpu_group not in {"unhealthy", "switching"} and shared_http_client is not None
    payload = {
        "status": "ok" if healthy else "degraded",
        "current_gpu_group": current_gpu_group or "unloaded",
        "persistent_gpu_group": _resolve_startup_gpu_group(),
        "active_gpu_requests": active_gpu_requests,
        "active_gpu_control_requests": active_gpu_control_requests,
        "queued_gpu_requests": _queued_gpu_requests(),
    }
    return JSONResponse(payload, status_code=200 if healthy else 503)


@app.get("/queue")
async def list_gpu_queue():
    """Returns aggregate queue depths and oldest wait times, without a GPU lease."""
    now = time.monotonic()
    return {
        "max_pending_requests": MAX_PENDING_GPU_REQUESTS,
        "queue_timeout_seconds": GPU_QUEUE_TIMEOUT_SECONDS,
        "admin_token_required": ROUTER_ADMIN_TOKEN is not None,
        "active_gpu_requests": active_gpu_requests,
        "active_gpu_control_requests": active_gpu_control_requests,
        "default_restore_pending": restore_task is not None and not restore_task.done(),
        "groups": {
            group: {
                "queued": len(queue),
                "oldest_wait_seconds": round(now - queue[0].enqueued_at, 1) if queue else 0.0,
            }
            for group, queue in gpu_queues.items()
        },
    }


# ================= UNIFIED LLAMA.CPP ENDPOINTS (MODEL-REGISTRY DRIVEN) =================
@app.api_route("/v1/systemone", methods=["POST"])
@app.api_route("/systemone", methods=["POST"])
@app.api_route("/v1/embeddings", methods=["POST"])
@app.api_route("/v1/rerank", methods=["POST"])
@app.api_route("/v1/score", methods=["POST"])
@app.api_route("/embeddings", methods=["POST"])
@app.api_route("/embedding", methods=["POST"])
@app.api_route("/rerank", methods=["POST"])
@app.api_route("/scoring", methods=["POST"])
@app.api_route("/v1/chat/completions", methods=["POST"])
@app.api_route("/v1/completions", methods=["POST"])
@app.api_route("/v1/responses", methods=["POST"])
@app.api_route("/v1/audio/{path:path}", methods=["POST"])
@app.api_route("/v1/messages", methods=["GET", "POST"])
@app.api_route("/v1/messages/{path:path}", methods=["GET", "POST"])
@app.api_route("/v1/slots", methods=["GET", "POST"])
@app.api_route("/v1/slots/{path:path}", methods=["GET", "POST"])
@app.api_route("/v1/tokenize", methods=["POST"])
@app.api_route("/completion", methods=["POST"])
@app.api_route("/tokenize", methods=["POST"])
@app.api_route("/detokenize", methods=["POST"])
@app.api_route("/apply-template", methods=["POST"])
@app.api_route("/infill", methods=["POST"])
@app.api_route("/props", methods=["GET"])
@app.api_route("/slots", methods=["GET", "POST"])
@app.api_route("/slots/{path:path}", methods=["GET", "POST"])
@app.api_route("/metrics", methods=["GET"])
@app.api_route("/lora-adapters", methods=["GET", "POST"])
async def route_llama_all(request: Request):
    backend_id, model_name = await resolve_llama_target(request)
    async with acquire_backend(backend_id) as cfg:
        _record_model_usage(backend_id, model_name)
        return await proxy_request(cfg, request)


# ================= DISCOVERY / ENDPOINT CATALOG =================
@app.get("/endpoints", summary="Catalog of backends, registered models, and router state")
@app.get("/v1/endpoints", summary="Catalog of backends, registered models, and router state")
async def list_supported_endpoints():
    startup_gpu_group = _resolve_startup_gpu_group()
    idle_seconds = round(time.monotonic() - last_gpu_activity_at, 1)
    remaining_idle = (
        max(0.0, round(IDLE_TIMEOUT_SECONDS - idle_seconds, 1))
        if (
            IDLE_TIMEOUT_SECONDS > 0
            and current_gpu_group not in (None, "unloaded", "unhealthy", "switching", startup_gpu_group)
            and active_gpu_requests == 0
            and _queued_gpu_requests() == 0
        )
        else None
    )
    return {
        "status": "degraded" if current_gpu_group in {"unhealthy", "switching"} else "online",
        "current_gpu_group": current_gpu_group or "unloaded",
        "persistent_gpu_group": startup_gpu_group,
        "active_gpu_requests": active_gpu_requests,
        "active_gpu_control_requests": active_gpu_control_requests,
        "queued_gpu_requests": _queued_gpu_requests(),
        "queue_capacity": MAX_PENDING_GPU_REQUESTS,
        "queue_timeout_seconds": GPU_QUEUE_TIMEOUT_SECONDS,
        "pending_switches": pending_switches,
        "default_restore_pending": restore_task is not None and not restore_task.done(),
        "idle_timeout_minutes": IDLE_TIMEOUT_MINUTES,
        "seconds_until_temporary_group_unload": remaining_idle,
        "default_llama_backend": DEFAULT_LLAMA_BACKEND,
        "backends": {
            bid: {
                "url": cfg.url,
                "service": cfg.service,
                "gpu_group": cfg.gpu_group or "cpu_always_on",
                "max_concurrency": cfg.max_concurrency,
                "default_startup": cfg.default_startup,
                "active_requests": active_requests_by_backend[bid],
                "loaded_temp_models": sorted(loaded_temp_models_by_backend[bid]),
                "active": cfg.gpu_group in (current_gpu_group, None),
            }
            for bid, cfg in BACKENDS.items()
        },
        "registered_models": {
            model_name: {
                "backend_id": model_config.backend_id,
                "default_startup": model_config.default_startup,
            }
            for model_name, model_config in MODELS.items()
        },
    }