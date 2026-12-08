"""Registry-driven proxy and GPU model scheduler.

Run one Uvicorn worker because scheduling state is process-local. Keep this
service private; set ``ROUTER_ADMIN_TOKEN`` to protect lifecycle endpoints.
Router-mode llama.cpp services should use ``--models-autoload 0`` and set
``--models-max`` to each backend's ``max_loaded_models`` value.
"""

import asyncio
import hmac
import json
import os
import time
from collections import OrderedDict, deque
from collections.abc import Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from typing import AsyncIterator

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse


# ================= OPERATIONAL CONSTANTS =================
IDLE_TIMEOUT_MINUTES = float(os.getenv("GPU_IDLE_TIMEOUT_MINUTES", "15"))
IDLE_TIMEOUT_SECONDS = IDLE_TIMEOUT_MINUTES * 60.0
IDLE_CHECK_INTERVAL_SECONDS = 15.0
DEFAULT_RESTORE_DELAY_SECONDS = float(os.getenv("GPU_DEFAULT_RESTORE_DELAY_SECONDS", "2.0"))
MAX_PENDING_GPU_REQUESTS = max(1, int(os.getenv("GPU_MAX_PENDING_REQUESTS", "32")))
GPU_QUEUE_TIMEOUT_SECONDS = max(1.0, float(os.getenv("GPU_QUEUE_TIMEOUT_SECONDS", "900")))
MAX_GROUP_BATCH_REQUESTS = max(1, int(os.getenv("GPU_GROUP_MAX_BATCH_REQUESTS", "8")))
MAX_GROUP_DWELL_SECONDS = max(1.0, float(os.getenv("GPU_GROUP_MAX_DWELL_SECONDS", "30")))
VRAM_SAFETY_MARGIN_MB = max(0, int(os.getenv("GPU_VRAM_SAFETY_MARGIN_MB", "512")))
ROUTER_ADMIN_TOKEN = os.getenv("ROUTER_ADMIN_TOKEN") or None
HOP_BY_HOP_HEADERS = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
}
PRIVATE_REQUEST_HEADERS = {
    "authorization",
    "cookie",
    "proxy-authorization",
    "x-router-admin-token",
}


# ================= BACKEND & MODEL REGISTRIES =================
@dataclass
class BackendConfig:
    url: str
    service: str
    gpu_group: str | None
    route_prefixes: tuple[str, ...] = ()
    supports_model_lifecycle: bool = True
    max_concurrency: int = 1
    max_loaded_models: int = 1
    persistent: bool = False
    default_unlabeled: bool = False
    health_endpoints: tuple[str, ...] = ("/health", "/v1/models")
    startup_timeout: int = 90
    request_timeout: float = 300.0
    sem: asyncio.Semaphore = field(init=False)
    boot_lock: asyncio.Lock = field(init=False)
    model_lock: asyncio.Lock = field(init=False)
    model_freed_event: asyncio.Event = field(init=False)

    def __post_init__(self) -> None:
        self.sem = asyncio.Semaphore(self.max_concurrency)
        self.boot_lock = asyncio.Lock()
        self.model_lock = asyncio.Lock()
        self.model_freed_event = asyncio.Event()


@dataclass(frozen=True)
class ModelConfig:
    backend_id: str
    preload: bool = False
    persistent: bool = False
    default_target: bool = False


BACKENDS: dict[str, BackendConfig] = {
    "llama_main": BackendConfig(
        url="http://127.0.0.1:8080",
        service="llama-server",
        gpu_group="llama",
        default_unlabeled=True,
        route_prefixes=(
            "/v1/chat/completions", "/v1/completions", "/v1/responses",
            "/v1/messages", "/v1/tokenize", "/completion", "/tokenize",
            "/detokenize", "/apply-template", "/infill", "/props", "/slots",
            "/v1/slots", "/metrics", "/lora-adapters", "/v1/systemone", "/systemone",
        ),
    ),
    "llama_rag": BackendConfig(
        url="http://127.0.0.1:8082",
        service="llama-rag",
        gpu_group=None,
        max_concurrency=4,
        max_loaded_models=2,
        request_timeout=180.0,
        route_prefixes=(
            "/v1/embeddings", "/v1/rerank", "/v1/score", "/embeddings",
            "/embedding", "/rerank", "/scoring",
        ),
    ),
    "llama_pair": BackendConfig(
        url="http://127.0.0.1:8084",
        service="llama-pair",
        gpu_group="pair",
        max_concurrency=2,
        max_loaded_models=3,
        persistent=True,
        route_prefixes=("/v1/audio",),
    ),
    "sd_server": BackendConfig(
        url="http://127.0.0.1:8083",
        service="sd-server",
        gpu_group="pair",
        supports_model_lifecycle=False,
        persistent=True,
        route_prefixes=("/v1/images", "/v1/videos", "/sdapi", "/sdcpp"),
        health_endpoints=("/health", "/v1/models", "/sdapi/v1/sd-models"),
        startup_timeout=300,
        request_timeout=900.0,
    ),
}

MODELS: dict[str, ModelConfig] = {
    "bge-m3": ModelConfig("llama_rag", preload=True, persistent=True),
    "bge-reranker-v2-m3": ModelConfig("llama_rag", preload=True, persistent=True),
    "d1-omni-600m": ModelConfig("llama_pair", preload=True, persistent=True),
    "qwen-3.5-0.8b-vision": ModelConfig("llama_pair", preload=True, persistent=True),
    "d1-omni-2b": ModelConfig("llama_pair"),
    "d1-2b": ModelConfig("llama_pair"),
    "qwen-3.5-9b-vision": ModelConfig("llama_pair"),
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


def validate_registries() -> None:
    default_backends = [bid for bid, cfg in BACKENDS.items() if cfg.default_unlabeled]
    if len(default_backends) != 1:
        raise RuntimeError("Exactly one backend must be marked default_unlabeled")

    persistent_groups: set[str] = set()
    for cfg in BACKENDS.values():
        if cfg.max_concurrency < 1 or cfg.max_loaded_models < 1:
            raise RuntimeError("Backend concurrency and model capacity must be positive")
        if cfg.persistent and cfg.gpu_group is not None:
            persistent_groups.add(cfg.gpu_group)

    defaults_by_backend: dict[str, int] = {}
    persistent_by_backend: dict[str, int] = {}
    for model_name, model_cfg in MODELS.items():
        if model_cfg.backend_id not in BACKENDS:
            raise RuntimeError(f"Model '{model_name}' references an unknown backend")
        backend = BACKENDS[model_cfg.backend_id]
        if (model_cfg.preload or model_cfg.persistent or model_cfg.default_target) and not backend.supports_model_lifecycle:
            raise RuntimeError(f"Model '{model_name}' requires unsupported lifecycle operations")
        if model_cfg.default_target:
            defaults_by_backend[model_cfg.backend_id] = defaults_by_backend.get(model_cfg.backend_id, 0) + 1
        if model_cfg.persistent:
            persistent_by_backend[model_cfg.backend_id] = persistent_by_backend.get(model_cfg.backend_id, 0) + 1
            if backend.gpu_group is not None:
                persistent_groups.add(backend.gpu_group)

    if len(persistent_groups) > 1:
        raise RuntimeError("Persistent GPU configuration spans more than one GPU group")
    if any(count > 1 for count in defaults_by_backend.values()):
        raise RuntimeError("A backend may have at most one default_target model")
    for backend_id, count in persistent_by_backend.items():
        if count > BACKENDS[backend_id].max_loaded_models:
            raise RuntimeError(f"Persistent models exceed capacity for backend '{backend_id}'")


def _resolve_persistent_gpu_group() -> str | None:
    groups = {
        cfg.gpu_group for cfg in BACKENDS.values()
        if cfg.persistent and cfg.gpu_group is not None
    }
    groups.update(
        BACKENDS[model.backend_id].gpu_group
        for model in MODELS.values()
        if model.persistent and BACKENDS[model.backend_id].gpu_group is not None
    )
    if len(groups) > 1:
        raise RuntimeError("Persistent GPU configuration spans more than one GPU group")
    return next(iter(groups), None)


@dataclass
class LoadedModelEntry:
    model_name: str
    vram_mb: int | None
    persistent: bool
    in_flight: int = 0
    last_used_at: float = field(default_factory=time.monotonic)


@dataclass
class GPURequest:
    backend_id: str
    future: asyncio.Future
    enqueued_at: float
    model_name: str | None = None
    exclusive: bool = False
    granted: bool = False
    released: bool = False


@dataclass
class BackendLease:
    config: BackendConfig
    gpu_request: GPURequest | None = None


class _ModelLeaseUpgradeRequired(Exception):
    pass


# ================= PROCESS-LOCAL SCHEDULER STATE =================
GPU_GROUPS = tuple(dict.fromkeys(cfg.gpu_group for cfg in BACKENDS.values() if cfg.gpu_group))
gpu_queues: dict[str, deque[GPURequest]] = {group: deque() for group in GPU_GROUPS}
active_gpu_requests = 0
active_exclusive_requests = 0
active_requests_by_backend = {backend_id: 0 for backend_id in BACKENDS}
group_batch_requests = 0
group_batch_started_at = time.monotonic()
current_gpu_group: str | None = "unloaded"
pending_switches = 0
admission_paused = False
last_gpu_activity_at = time.monotonic()
state_condition = asyncio.Condition()
unload_operation_lock = asyncio.Lock()
lru_tables: dict[str, OrderedDict[str, LoadedModelEntry]] = {
    backend_id: OrderedDict()
    for backend_id, cfg in BACKENDS.items()
    if cfg.supports_model_lifecycle
}
measured_vram_mb: dict[str, int] = {}
shared_http_client: httpx.AsyncClient | None = None
lifecycle_tasks: set[asyncio.Task] = set()
restore_task: asyncio.Task | None = None


def services_for_gpu_group(group: str) -> list[str]:
    return [cfg.service for cfg in BACKENDS.values() if cfg.gpu_group == group]


def all_gpu_services() -> list[str]:
    return [cfg.service for cfg in BACKENDS.values() if cfg.gpu_group is not None]


async def run_systemctl(command: str, *services: str) -> tuple[bool, str]:
    if not services:
        return True, ""
    arguments = ["systemctl", command, *services]
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=60.0)
    except asyncio.TimeoutError:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        return False, "systemctl command timed out"
    except asyncio.CancelledError:
        if process is not None and process.returncode is None:
            process.kill()
            await asyncio.shield(process.wait())
        raise
    except OSError as exc:
        return False, str(exc)
    if process.returncode != 0:
        return False, stdout.decode().strip() or stderr.decode().strip()
    return True, stdout.decode().strip()


async def service_is_active(service: str) -> bool:
    success, output = await run_systemctl("is-active", service)
    if success:
        return output.strip() == "active"
    if output.strip() in {"inactive", "failed"}:
        return False
    raise RuntimeError(f"Could not determine service state: {output}")


async def detect_initial_gpu_group() -> str:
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
        print("[Router Error] Multiple exclusive GPU groups are active")
        return "unhealthy"
    return next(iter(active_groups), "unloaded")


async def check_health(cfg: BackendConfig) -> bool:
    deadline = time.monotonic() + cfg.startup_timeout
    while time.monotonic() < deadline:
        client = shared_http_client
        for endpoint in cfg.health_endpoints:
            try:
                if client is None:
                    async with httpx.AsyncClient() as temporary_client:
                        response = await temporary_client.get(f"{cfg.url}{endpoint}", timeout=2.0)
                else:
                    response = await client.get(f"{cfg.url}{endpoint}", timeout=2.0)
                if response.status_code == 200:
                    return True
            except httpx.HTTPError:
                continue
        await asyncio.sleep(1.0)
    return False


async def ensure_cpu_backend_ready(backend_id: str) -> None:
    cfg = BACKENDS[backend_id]
    client = shared_http_client
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=2.0) as temporary_client:
                response = await temporary_client.get(f"{cfg.url}/health")
        else:
            response = await client.get(f"{cfg.url}/health", timeout=2.0)
        if response.status_code == 200:
            return
    except httpx.HTTPError:
        pass

    async with cfg.boot_lock:
        try:
            client = shared_http_client
            if client is None:
                async with httpx.AsyncClient(timeout=2.0) as temporary_client:
                    response = await temporary_client.get(f"{cfg.url}/health")
            else:
                response = await client.get(f"{cfg.url}/health", timeout=2.0)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        success, error = await run_systemctl("start", cfg.service)
        if not success:
            raise HTTPException(status_code=500, detail=f"Failed to start backend: {error}")
        if not await check_health(cfg):
            raise HTTPException(status_code=500, detail="Backend health check failed")


async def get_gpu_vram_stats() -> tuple[int, int] | None:
    command = (
        "nvidia-smi",
        "--query-gpu=memory.used,memory.free",
        "--format=csv,noheader,nounits",
    )
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=5.0)
    except (OSError, asyncio.TimeoutError):
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        return None
    if process.returncode != 0:
        return None
    try:
        rows = [line.strip().split(",") for line in stdout.decode().splitlines() if line.strip()]
        values = [(int(row[0].strip()), int(row[1].strip())) for row in rows if len(row) == 2]
    except (UnicodeDecodeError, ValueError):
        return None
    if not values:
        return None
    return sum(row[0] for row in values), sum(row[1] for row in values)


def _parse_loaded_model_names(payload: object) -> list[str]:
    if isinstance(payload, dict):
        items = payload.get("data", payload.get("models", []))
    else:
        items = payload
    if not isinstance(items, list):
        return []
    names = []
    for item in items:
        name = item if isinstance(item, str) else item.get("id") if isinstance(item, dict) else None
        if isinstance(name, str) and name:
            names.append(name)
    return names

def _parse_resident_model_names(payload: object) -> list[str]:
    """Returns only models actively loaded in VRAM/RAM (handles llama.cpp router status objects)."""
    items = payload.get("data", payload.get("models", [])) if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return []
    loaded = []
    for item in items:
        if isinstance(item, str) and item:
            loaded.append(item)
        elif isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
            status = item.get("status")
            if isinstance(status, dict):
                state = status.get("value") or status.get("state")
                if state != "loaded":
                    continue
            elif isinstance(status, str) and status != "loaded":
                continue
            loaded.append(item["id"])
    return loaded

async def sync_backend_loaded_models(backend_id: str) -> None:
    cfg = BACKENDS[backend_id]
    if not cfg.supports_model_lifecycle:
        return
    client = shared_http_client
    if client is None:
        raise RuntimeError("Router HTTP client is not ready")
    try:
        response = await client.get(f"{cfg.url}/v1/models", timeout=10.0)
        response.raise_for_status()
        names = _parse_resident_model_names(response.json())
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError(f"Could not reconcile loaded models for backend '{backend_id}'") from exc

    table = lru_tables[backend_id]
    async with cfg.model_lock:
        present = set(names)
        for name in list(table):
            if name not in present and table[name].in_flight == 0:
                del table[name]
        for name in names:
            existing = table.get(name)
            if existing is not None:
                continue
            model_cfg = MODELS.get(name)
            table[name] = LoadedModelEntry(
                model_name=name,
                vram_mb=measured_vram_mb.get(name),
                persistent=model_cfg.persistent if model_cfg else False,
            )


def _pick_eviction_victim(
    table: OrderedDict[str, LoadedModelEntry],
    deficit_mb: int | None,
) -> LoadedModelEntry | None:
    available = [entry for entry in table.values() if entry.in_flight == 0]
    tier = [entry for entry in available if not entry.persistent]
    if not tier:
        tier = [entry for entry in available if entry.persistent]
    if not tier:
        return None

    if deficit_mb is not None and deficit_mb > 0:
        fitting = [entry for entry in tier if (entry.vram_mb or 0) >= deficit_mb]
        if fitting:
            return min(fitting, key=lambda entry: (entry.vram_mb or 0, entry.last_used_at))
    return min(tier, key=lambda entry: (-(entry.vram_mb or 0), entry.last_used_at))


def _capacity_pressure(
    cfg: BackendConfig,
    table: OrderedDict[str, LoadedModelEntry],
    free_mb: int | None,
    needed_mb: int | None,
) -> tuple[bool, int | None]:
    slot_pressure = len(table) + 1 > cfg.max_loaded_models
    if cfg.gpu_group is None or free_mb is None:
        return slot_pressure, None
    available_mb = free_mb - VRAM_SAFETY_MARGIN_MB
    if needed_mb is not None and available_mb < needed_mb:
        return True, needed_mb - available_mb
    if needed_mb is None and free_mb <= VRAM_SAFETY_MARGIN_MB:
        return True, None
    return slot_pressure, None


async def _post_model_lifecycle(
    cfg: BackendConfig,
    action: str,
    model_name: str,
) -> httpx.Response:
    client = shared_http_client
    if client is None:
        raise HTTPException(status_code=503, detail="Router HTTP client is not ready")
    try:
        response = await client.post(
            f"{cfg.url}/models/{action}",
            json={"model": model_name},
            timeout=cfg.request_timeout,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=507, detail=f"Model {action} failed: {exc}") from exc
    return response


async def _unload_model_locked(
    backend_id: str,
    model_name: str,
) -> bool:
    cfg = BACKENDS[backend_id]
    table = lru_tables[backend_id]
    before = await get_gpu_vram_stats()
    response = await _post_model_lifecycle(cfg, "unload", model_name)
    if response.status_code not in range(200, 300) and response.status_code != 404:
        raise HTTPException(status_code=507, detail=f"Could not unload model '{model_name}'")
    after = await get_gpu_vram_stats()
    if before is not None and after is not None and before[0] - after[0] > 0:
        measured_vram_mb[model_name] = before[0] - after[0]
    table.pop(model_name, None)
    cfg.model_freed_event.set()
    return True


async def _load_model_locked(
    backend_id: str,
    model_name: str,
) -> LoadedModelEntry:
    cfg = BACKENDS[backend_id]
    before = await get_gpu_vram_stats()
    response = await _post_model_lifecycle(cfg, "load", model_name)
    if response.status_code < 200 or response.status_code >= 300:
        raise HTTPException(status_code=507, detail=f"Could not load model '{model_name}'")
    after = await get_gpu_vram_stats()
    vram_mb = measured_vram_mb.get(model_name)
    if before is not None and after is not None and cfg.gpu_group is not None:
        vram_mb = max(1, after[0] - before[0])
        measured_vram_mb[model_name] = vram_mb
    model_cfg = MODELS[model_name]
    entry = LoadedModelEntry(
        model_name=model_name,
        vram_mb=vram_mb,
        persistent=model_cfg.persistent,
        in_flight=1,
    )
    lru_tables[backend_id][model_name] = entry
    lru_tables[backend_id].move_to_end(model_name)
    return entry


@asynccontextmanager
async def acquire_model(
    backend_id: str,
    model_name: str,
    *,
    backend_lease: BackendLease | None = None,
    exclusive_gpu_lease: bool = True,
) -> AsyncIterator[None]:
    cfg = BACKENDS[backend_id]
    if not cfg.supports_model_lifecycle:
        yield
        return

    table = lru_tables[backend_id]
    deadline = asyncio.get_running_loop().time() + cfg.request_timeout
    while True:
        wait_for_model = False
        async with cfg.model_lock:
            entry = table.get(model_name)
            if entry is not None:
                table.move_to_end(model_name)
                entry.last_used_at = time.monotonic()
                entry.in_flight += 1
                break

            if cfg.gpu_group is not None and not exclusive_gpu_lease:
                raise _ModelLeaseUpgradeRequired

            stats = await get_gpu_vram_stats()
            free_mb = stats[1] if stats is not None else None
            pressure, deficit_mb = _capacity_pressure(
                cfg, table, free_mb, measured_vram_mb.get(model_name)
            )
            while pressure:
                victim = _pick_eviction_victim(table, deficit_mb)
                if victim is not None:
                    await _unload_model_locked(backend_id, victim.model_name)
                    stats = await get_gpu_vram_stats()
                    free_mb = stats[1] if stats is not None else None
                    pressure, deficit_mb = _capacity_pressure(
                        cfg, table, free_mb, measured_vram_mb.get(model_name)
                    )
                    continue
                if any(item.in_flight > 0 for item in table.values()):
                    cfg.model_freed_event.clear()
                    wait_for_model = True
                break

            if not wait_for_model:
                try:
                    entry = await _load_model_locked(backend_id, model_name)
                    break
                except HTTPException:
                    victim = _pick_eviction_victim(table, None)
                    if victim is not None:
                        await _unload_model_locked(backend_id, victim.model_name)
                        continue
                    if any(item.in_flight > 0 for item in table.values()):
                        cfg.model_freed_event.clear()
                        wait_for_model = True
                        continue
                    raise

        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise HTTPException(status_code=507, detail="Timed out waiting for an in-flight model to be released")
        try:
            await asyncio.wait_for(cfg.model_freed_event.wait(), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=507, detail="Timed out waiting for an in-flight model to be released") from exc

    try:
        await _downgrade_backend_lease(backend_lease)
        yield
    finally:
        async with cfg.model_lock:
            current = table.get(model_name)
            if current is entry:
                entry.in_flight = max(0, entry.in_flight - 1)
                entry.last_used_at = time.monotonic()
                table.move_to_end(model_name)
            cfg.model_freed_event.set()


async def _ensure_model_loaded(backend_id: str, model_name: str) -> None:
    async with acquire_model(backend_id, model_name):
        return


async def _preload_models_for_backends(backend_ids: set[str]) -> None:
    for model_name, model_cfg in MODELS.items():
        if model_cfg.backend_id not in backend_ids or not (model_cfg.preload or model_cfg.persistent):
            continue
        await _ensure_model_loaded(model_cfg.backend_id, model_name)


def _cancel_scheduled_restore() -> None:
    global restore_task
    if restore_task is asyncio.current_task():
        return
    if restore_task is not None and not restore_task.done():
        restore_task.cancel()
    restore_task = None


async def _switch_gpu_group(target_group: str) -> None:
    global current_gpu_group
    if target_group not in GPU_GROUPS:
        raise HTTPException(status_code=500, detail="Unknown GPU group")
    if current_gpu_group == target_group:
        return

    other_backends = [
        (backend_id, cfg) for backend_id, cfg in BACKENDS.items()
        if cfg.gpu_group is not None and cfg.gpu_group != target_group
    ]
    target_backends = [
        (backend_id, cfg) for backend_id, cfg in BACKENDS.items()
        if cfg.gpu_group == target_group
    ]
    success, error = await run_systemctl("stop", *(cfg.service for _, cfg in other_backends))
    if not success:
        current_gpu_group = "unhealthy"
        raise HTTPException(status_code=503, detail=f"Could not stop conflicting services: {error}")
    if other_backends:
        await asyncio.sleep(1.5)
    try:
        active_services = [
            cfg.service for _, cfg in other_backends if await service_is_active(cfg.service)
        ]
    except RuntimeError as exc:
        current_gpu_group = "unhealthy"
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if active_services:
        current_gpu_group = "unhealthy"
        raise HTTPException(status_code=503, detail="Conflicting GPU services remain active")

    for backend_id, cfg in other_backends:
        if cfg.supports_model_lifecycle:
            lru_tables[backend_id].clear()
    success, error = await run_systemctl("start", *(cfg.service for _, cfg in target_backends))
    if not success:
        current_gpu_group = "unhealthy"
        raise HTTPException(status_code=500, detail=f"Could not start GPU services: {error}")
    healthy = await asyncio.gather(*(check_health(cfg) for _, cfg in target_backends))
    if not all(healthy):
        await run_systemctl("stop", *(cfg.service for _, cfg in target_backends))
        current_gpu_group = "unhealthy"
        raise HTTPException(status_code=500, detail="GPU backend health check failed")

    current_gpu_group = target_group
    try:
        await asyncio.gather(*(
            sync_backend_loaded_models(backend_id)
            for backend_id, cfg in target_backends
            if cfg.supports_model_lifecycle
        ))
        await _preload_models_for_backends({backend_id for backend_id, _ in target_backends})
    except Exception as exc:
        await run_systemctl("stop", *(cfg.service for _, cfg in target_backends))
        current_gpu_group = "unhealthy"
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(status_code=500, detail=f"Could not restore GPU models: {exc}") from exc


async def _complete_gpu_group_switch(target_group: str) -> None:
    global current_gpu_group, pending_switches, group_batch_started_at, group_batch_requests
    error: HTTPException | None = None
    try:
        await _switch_gpu_group(target_group)
    except asyncio.CancelledError:
        error = HTTPException(status_code=503, detail="GPU group switch was interrupted")
    except HTTPException as exc:
        error = exc
    except Exception as exc:
        error = HTTPException(status_code=503, detail=f"GPU group switch failed: {exc}")
    async with state_condition:
        pending_switches -= 1
        if error is not None:
            current_gpu_group = "unhealthy"
            _fail_queued_requests(error)
        else:
            group_batch_started_at = time.monotonic()
            group_batch_requests = 0
            await _pump_scheduler_locked()
        state_condition.notify_all()


def _cpu_backend_ids() -> set[str]:
    return {
        backend_id for backend_id, cfg in BACKENDS.items()
        if cfg.gpu_group is None
    }


async def load_startup_models() -> None:
    cpu_backends = _cpu_backend_ids()
    for backend_id in cpu_backends:
        await ensure_cpu_backend_ready(backend_id)
        await sync_backend_loaded_models(backend_id)
    await _preload_models_for_backends(cpu_backends)

    persistent_group = _resolve_persistent_gpu_group()
    if persistent_group is None:
        return
    if current_gpu_group == "unloaded":
        await _switch_gpu_group(persistent_group)
        return
    if current_gpu_group == persistent_group:
        backends = {
            backend_id for backend_id, cfg in BACKENDS.items()
            if cfg.gpu_group == persistent_group and cfg.supports_model_lifecycle
        }
        await asyncio.gather(*(sync_backend_loaded_models(backend_id) for backend_id in backends))
        await _preload_models_for_backends(backends)
    elif current_gpu_group not in {"unloaded", "unhealthy", "switching"}:
        active_backends = {
            backend_id for backend_id, cfg in BACKENDS.items()
            if cfg.gpu_group == current_gpu_group and cfg.supports_model_lifecycle
        }
        await asyncio.gather(*(sync_backend_loaded_models(backend_id) for backend_id in active_backends))


def _needs_default_restore() -> bool:
    persistent_group = _resolve_persistent_gpu_group()
    if persistent_group is None or current_gpu_group in {None, "unloaded", "unhealthy", "switching"}:
        return False
    if current_gpu_group != persistent_group:
        return True
    has_temporary_model = any(
        entry and not entry.persistent
        for backend_id, cfg in BACKENDS.items()
        if cfg.gpu_group == persistent_group and cfg.supports_model_lifecycle
        for entry in lru_tables[backend_id].values()
    )
    has_missing_default = any(
        model_cfg.backend_id in lru_tables
        and BACKENDS[model_cfg.backend_id].gpu_group == persistent_group
        and (model_cfg.preload or model_cfg.persistent)
        and model_name not in lru_tables[model_cfg.backend_id]
        for model_name, model_cfg in MODELS.items()
    )
    return has_temporary_model or has_missing_default


async def _unload_temporary_models(backend_id: str) -> None:
    cfg = BACKENDS[backend_id]
    table = lru_tables[backend_id]
    async with cfg.model_lock:
        temporary = [entry for entry in table.values() if not entry.persistent and entry.in_flight == 0]
        for entry in temporary:
            await _unload_model_locked(backend_id, entry.model_name)


async def _restore_defaults_after_delay() -> None:
    global current_gpu_group, pending_switches, group_batch_requests, group_batch_started_at
    try:
        await asyncio.sleep(DEFAULT_RESTORE_DELAY_SECONDS)
        async with state_condition:
            if (
                admission_paused or pending_switches or active_gpu_requests
                or _queued_gpu_requests() or current_gpu_group in {None, "unloaded", "unhealthy", "switching"}
            ):
                return
            persistent_group = _resolve_persistent_gpu_group()
            if persistent_group is None:
                return
            if current_gpu_group != persistent_group:
                pending_switches += 1
                current_gpu_group = "switching"
                switch_group = persistent_group
                restore_backends: set[str] = set()
            else:
                switch_group = None
                restore_backends = {
                    backend_id for backend_id, cfg in BACKENDS.items()
                    if cfg.gpu_group == persistent_group and cfg.supports_model_lifecycle
                }

        if switch_group is not None:
            try:
                await _switch_gpu_group(switch_group)
                group_batch_started_at = time.monotonic()
                group_batch_requests = 0
            finally:
                async with state_condition:
                    pending_switches -= 1
                    if current_gpu_group == "switching":
                        current_gpu_group = "unhealthy"
                    await _pump_scheduler_locked()
                    state_condition.notify_all()
            return

        for backend_id in restore_backends:
            async with state_condition:
                if active_gpu_requests or _queued_gpu_requests() or current_gpu_group != persistent_group:
                    return
            async with acquire_backend(backend_id, exclusive=True):
                await _unload_temporary_models(backend_id)
        for backend_id in restore_backends:
            async with state_condition:
                if active_gpu_requests or _queued_gpu_requests() or current_gpu_group != persistent_group:
                    return
            async with acquire_backend(backend_id, exclusive=True):
                await _preload_models_for_backends({backend_id})
    except asyncio.CancelledError:
        return
    except Exception as exc:
        print(f"[Router Warning] Default model restoration failed: {exc}")


async def _unload_all_gpu_models(only_if_idle: bool = False) -> bool:
    global current_gpu_group, pending_switches, admission_paused
    global group_batch_started_at, group_batch_requests
    async with unload_operation_lock:
        async with state_condition:
            _cancel_scheduled_restore()
            if only_if_idle:
                elapsed = time.monotonic() - last_gpu_activity_at
                if (
                    current_gpu_group in {None, "unloaded"}
                    or current_gpu_group == _resolve_persistent_gpu_group()
                    or active_gpu_requests or _queued_gpu_requests() or pending_switches
                    or elapsed < IDLE_TIMEOUT_SECONDS
                ):
                    return False
            else:
                admission_paused = True
                _fail_queued_requests(HTTPException(status_code=503, detail="GPU services are being unloaded"))
            try:
                await state_condition.wait_for(lambda: active_gpu_requests == 0 and pending_switches == 0)
            except BaseException:
                admission_paused = False
                await _pump_scheduler_locked()
                raise
            persistent_group = _resolve_persistent_gpu_group()
            target_group = persistent_group if only_if_idle else None
            pending_switches += 1
            current_gpu_group = "switching"

        try:
            if target_group is not None:
                await _switch_gpu_group(target_group)
                group_batch_started_at = time.monotonic()
                group_batch_requests = 0
            else:
                success, error = await run_systemctl("stop", *all_gpu_services())
                if not success:
                    raise HTTPException(status_code=503, detail=f"Could not stop GPU services: {error}")
                if GPU_GROUPS:
                    await asyncio.sleep(1.5)
                active = [service for service in all_gpu_services() if await service_is_active(service)]
                if active:
                    raise HTTPException(status_code=503, detail="GPU services remain active")
                for backend_id, cfg in BACKENDS.items():
                    if cfg.gpu_group is not None and cfg.supports_model_lifecycle:
                        lru_tables[backend_id].clear()
                current_gpu_group = "unloaded"
            return True
        except Exception:
            current_gpu_group = "unhealthy"
            raise
        finally:
            async with state_condition:
                pending_switches -= 1
                admission_paused = False
                await _pump_scheduler_locked()
                state_condition.notify_all()


async def idle_watchdog_loop() -> None:
    if IDLE_TIMEOUT_SECONDS <= 0:
        return
    while True:
        await asyncio.sleep(IDLE_CHECK_INTERVAL_SECONDS)
        try:
            if (
                current_gpu_group not in {None, "unloaded", "unhealthy", "switching", _resolve_persistent_gpu_group()}
                and active_gpu_requests == 0
                and _queued_gpu_requests() == 0
                and pending_switches == 0
                and time.monotonic() - last_gpu_activity_at >= IDLE_TIMEOUT_SECONDS
            ):
                await _unload_all_gpu_models(only_if_idle=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[Router Error] Idle watchdog failed: {exc}")


def _queued_gpu_requests() -> int:
    return sum(len(queue) for queue in gpu_queues.values())


def _fail_queued_requests(error: HTTPException) -> None:
    for queue in gpu_queues.values():
        while queue:
            queued = queue.popleft()
            if not queued.future.done():
                queued.future.set_exception(error)


def _remove_queued_request(request: GPURequest) -> None:
    group = BACKENDS[request.backend_id].gpu_group
    if group is None:
        return
    try:
        gpu_queues[group].remove(request)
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


async def _downgrade_backend_lease(lease: BackendLease | None) -> None:
    global active_exclusive_requests
    request = lease.gpu_request if lease is not None else None
    if request is None:
        return
    async with state_condition:
        if not request.exclusive or request.released:
            return
        request.exclusive = False
        active_exclusive_requests -= 1
        await _pump_scheduler_locked()
        state_condition.notify_all()


def _should_yield_group(group: str) -> bool:
    waiting_elsewhere = any(name != group and queue for name, queue in gpu_queues.items())
    return bool(waiting_elsewhere) and (
        group_batch_requests >= MAX_GROUP_BATCH_REQUESTS
        or time.monotonic() - group_batch_started_at >= MAX_GROUP_DWELL_SECONDS
    )


def _select_next_group() -> str | None:
    waiting = [group for group, queue in gpu_queues.items() if queue]
    if not waiting:
        return None
    if current_gpu_group in waiting and not _should_yield_group(current_gpu_group):
        return current_gpu_group
    alternatives = [group for group in waiting if group != current_gpu_group]
    candidates = alternatives if current_gpu_group in waiting and alternatives else waiting
    return min(candidates, key=lambda group: gpu_queues[group][0].enqueued_at)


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
        cfg = BACKENDS[request.backend_id]
        table = lru_tables.get(request.backend_id)
        if request.exclusive and request.model_name and table is not None:
            if request.model_name in table:
                request.exclusive = False
        if request.exclusive:
            if active_gpu_requests:
                break
            queue.remove(request)
            _grant_gpu_request(request)
            break
        if active_requests_by_backend[request.backend_id] >= cfg.max_concurrency:
            continue
        queue.remove(request)
        _grant_gpu_request(request)


async def _pump_scheduler_locked() -> None:
    global current_gpu_group, pending_switches, restore_task
    if admission_paused or pending_switches or current_gpu_group == "unhealthy" or active_exclusive_requests:
        _cancel_scheduled_restore()
        if current_gpu_group == "unhealthy":
            _fail_queued_requests(HTTPException(status_code=503, detail="GPU scheduler is unhealthy"))
        return
    target_group = _select_next_group()
    if target_group is None:
        if active_gpu_requests == 0 and _needs_default_restore() and (restore_task is None or restore_task.done()):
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


@asynccontextmanager
async def acquire_backend(
    backend_id: str,
    exclusive: bool = False,
    model_name: str | None = None,
) -> AsyncIterator[BackendLease]:
    global last_gpu_activity_at
    cfg = BACKENDS[backend_id]
    if cfg.gpu_group is None:
        await ensure_cpu_backend_ready(backend_id)
        async with cfg.sem:
            active_requests_by_backend[backend_id] += 1
            try:
                yield BackendLease(cfg)
            finally:
                active_requests_by_backend[backend_id] -= 1
        return

    future = asyncio.get_running_loop().create_future()
    queued = GPURequest(
        backend_id,
        future,
        time.monotonic(),
        model_name=model_name,
        exclusive=exclusive,
    )
    async with state_condition:
        if admission_paused or current_gpu_group == "unhealthy" or _queued_gpu_requests() >= MAX_PENDING_GPU_REQUESTS:
            raise HTTPException(
                status_code=503,
                detail="GPU request admission is unavailable; retry later",
                headers={"Retry-After": "2"},
            )
        _cancel_scheduled_restore()
        gpu_queues[cfg.gpu_group].append(queued)
        last_gpu_activity_at = time.monotonic()
        await _pump_scheduler_locked()

    try:
        await asyncio.wait_for(asyncio.shield(future), timeout=GPU_QUEUE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError as exc:
        async with state_condition:
            if queued.granted:
                _release_gpu_request(queued)
            else:
                _remove_queued_request(queued)
                if not future.done():
                    future.cancel()
            await _pump_scheduler_locked()
        raise HTTPException(
            status_code=503,
            detail="Timed out waiting for GPU capacity; retry later",
            headers={"Retry-After": "2"},
        ) from exc
    except BaseException:
        async with state_condition:
            if queued.granted:
                _release_gpu_request(queued)
            else:
                _remove_queued_request(queued)
                if not future.done():
                    future.cancel()
            await _pump_scheduler_locked()
        if future.done() and not future.cancelled():
            future.exception()
        raise

    try:
        yield BackendLease(cfg, queued)
    finally:
        async with state_condition:
            _release_gpu_request(queued)
            last_gpu_activity_at = time.monotonic()
            await _pump_scheduler_locked()
            if active_gpu_requests == 0:
                state_condition.notify_all()


async def request_model_name(request: Request) -> str | None:
    model_name = request.query_params.get("model")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    is_json = content_type == "application/json" or content_type.endswith("+json")
    if request.method in {"POST", "PUT", "PATCH"} and is_json:
        body = await request.body()
        if body:
            try:
                payload = json.loads(body)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise HTTPException(status_code=400, detail="Request body must be valid JSON") from exc
            if model_name is None and isinstance(payload, dict) and "model" in payload:
                model_name = payload["model"]
                if not isinstance(model_name, str):
                    raise HTTPException(status_code=400, detail="Model name must be a string")
    if model_name == "":
        raise HTTPException(status_code=400, detail="Model name cannot be empty")
    return model_name


def _route_backend(path: str) -> str | None:
    prefixes = sorted(
        ((prefix, backend_id) for backend_id, cfg in BACKENDS.items() for prefix in cfg.route_prefixes),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    for prefix, backend_id in prefixes:
        if path == prefix or path.startswith(f"{prefix.rstrip('/')}/"):
            return backend_id
    return None


async def resolve_request_target(request: Request) -> tuple[str, str | None]:
    model_name = await request_model_name(request)
    if model_name is not None:
        model_cfg = MODELS.get(model_name)
        if model_cfg is None:
            raise HTTPException(status_code=404, detail=f"Unknown model '{model_name}'")
        return model_cfg.backend_id, model_name

    backend_id = _route_backend(request.url.path)
    if backend_id is None:
        backend_id = next(bid for bid, cfg in BACKENDS.items() if cfg.default_unlabeled)
    default_model = next(
        (name for name, cfg in MODELS.items() if cfg.backend_id == backend_id and cfg.default_target),
        None,
    )
    return backend_id, default_model


def _filtered_request_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {
        key: value for key, value in headers.items()
        if key.lower() not in HOP_BY_HOP_HEADERS | PRIVATE_REQUEST_HEADERS
    }


def _filtered_response_headers(headers: httpx.Headers) -> dict[str, str]:
    return {
        key: value for key, value in headers.items()
        if key.lower() not in HOP_BY_HOP_HEADERS and key.lower() != "content-encoding"
    }


async def proxy_request(
    backend_id: str,
    model_name: str | None,
    request: Request,
) -> Response:
    cfg = BACKENDS[backend_id]
    client = shared_http_client
    if client is None:
        raise HTTPException(status_code=503, detail="Router HTTP client is not ready")
    url = f"{cfg.url}{request.url.path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"
    body = await request.body()
    headers = _filtered_request_headers(request.headers)
    exclusive_load = False
    if model_name is not None and cfg.supports_model_lifecycle and cfg.gpu_group is not None:
        async with cfg.model_lock:
            exclusive_load = model_name not in lru_tables[backend_id]

    while True:
        stack = AsyncExitStack()
        try:
            backend_lease = await stack.enter_async_context(
                acquire_backend(
                    backend_id,
                    exclusive=exclusive_load,
                    model_name=model_name,
                )
            )
            if model_name is not None and cfg.supports_model_lifecycle:
                await stack.enter_async_context(acquire_model(
                    backend_id,
                    model_name,
                    backend_lease=backend_lease,
                    exclusive_gpu_lease=exclusive_load or cfg.gpu_group is None,
                ))
            upstream_request = client.build_request(
                request.method,
                url,
                headers=headers,
                content=body,
                timeout=cfg.request_timeout,
            )
            upstream = await client.send(upstream_request, stream=True)
            break
        except _ModelLeaseUpgradeRequired:
            await stack.aclose()
            exclusive_load = True
        except HTTPException:
            await stack.aclose()
            raise
        except httpx.RequestError as exc:
            await stack.aclose()
            raise HTTPException(status_code=502, detail=f"Backend request failed: {exc}") from exc
        except BaseException:
            await stack.aclose()
            raise

    async def stream_body() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await stack.aclose()

    return StreamingResponse(
        stream_body(),
        status_code=upstream.status_code,
        headers=_filtered_response_headers(upstream.headers),
    )


def require_admin_access(request: Request) -> None:
    if ROUTER_ADMIN_TOKEN is None:
        return
    supplied = request.headers.get("x-router-admin-token", "")
    if not hmac.compare_digest(supplied, ROUTER_ADMIN_TOKEN):
        raise HTTPException(status_code=401, detail="Router admin token is required")


async def _manual_unload_model(backend_id: str, model_name: str) -> None:
    cfg = BACKENDS[backend_id]
    if not cfg.supports_model_lifecycle:
        raise HTTPException(status_code=409, detail="Backend does not support model lifecycle operations")
    table = lru_tables[backend_id]
    deadline = asyncio.get_running_loop().time() + cfg.request_timeout
    while True:
        async with cfg.model_lock:
            entry = table.get(model_name)
            if entry is None:
                return
            if entry.in_flight == 0:
                await _unload_model_locked(backend_id, model_name)
                return
            cfg.model_freed_event.clear()
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise HTTPException(status_code=409, detail="Model is still in use")
        try:
            await asyncio.wait_for(cfg.model_freed_event.wait(), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=409, detail="Model is still in use") from exc


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    global shared_http_client, current_gpu_group, last_gpu_activity_at, group_batch_started_at, restore_task
    validate_registries()
    shared_http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
    )
    current_gpu_group = await detect_initial_gpu_group()
    if current_gpu_group in GPU_GROUPS:
        group_backends = [cfg for cfg in BACKENDS.values() if cfg.gpu_group == current_gpu_group]
        if not all(await asyncio.gather(*(check_health(cfg) for cfg in group_backends))):
            current_gpu_group = "unhealthy"
    last_gpu_activity_at = time.monotonic()
    group_batch_started_at = last_gpu_activity_at
    watchdog = asyncio.create_task(idle_watchdog_loop())
    try:
        await load_startup_models()
        if _needs_default_restore():
            restore_task = asyncio.create_task(_restore_defaults_after_delay())
        yield
    finally:
        _cancel_scheduled_restore()
        watchdog.cancel()
        await asyncio.gather(watchdog, *tuple(lifecycle_tasks), return_exceptions=True)
        if shared_http_client is not None:
            await shared_http_client.aclose()
            shared_http_client = None


app = FastAPI(title="Registry-Driven Master Router", lifespan=lifespan)


@app.api_route("/v1/models/unload", methods=["POST"])
@app.api_route("/models/unload", methods=["POST"])
async def handle_manual_unload(request: Request):
    require_admin_access(request)
    body = await request.body()
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if body and content_type != "application/json" and not content_type.endswith("+json"):
        raise HTTPException(status_code=400, detail="Model unload body must be JSON or empty")
    model_name = await request_model_name(request)
    if model_name is None:
        if body:
            raise HTTPException(status_code=400, detail="An empty body is required to stop all GPU services")
        await _unload_all_gpu_models()
        return {"status": "success", "message": "GPU services stopped"}
    model_cfg = MODELS.get(model_name)
    if model_cfg is None:
        raise HTTPException(status_code=404, detail=f"Unknown model '{model_name}'")
    if model_cfg.persistent:
        raise HTTPException(status_code=409, detail="Persistent models cannot be manually unloaded")
    backend_id = model_cfg.backend_id
    cfg = BACKENDS[backend_id]
    if cfg.gpu_group is not None and current_gpu_group != cfg.gpu_group:
        return {"status": "skipped", "message": "Model backend is not active"}
    async with acquire_backend(backend_id, exclusive=cfg.gpu_group is not None):
        await _manual_unload_model(backend_id, model_name)
    return {"status": "success", "model": model_name}


@app.api_route("/v1/models/load", methods=["POST"])
@app.api_route("/models/load", methods=["POST"])
async def handle_model_load(request: Request) -> dict:
    require_admin_access(request)
    model_name = await request_model_name(request)
    if model_name is None:
        raise HTTPException(status_code=400, detail="A model name is required")
    model_cfg = MODELS.get(model_name)
    if model_cfg is None:
        raise HTTPException(status_code=404, detail=f"Unknown model '{model_name}'")
    backend_id = model_cfg.backend_id
    cfg = BACKENDS[backend_id]
    async with acquire_backend(backend_id, exclusive=cfg.gpu_group is not None):
        if not cfg.supports_model_lifecycle:
            raise HTTPException(status_code=409, detail="Backend does not support model lifecycle operations")
        await _ensure_model_loaded(backend_id, model_name)
    return {"status": "loaded", "model": model_name}


@app.get("/models")
@app.get("/v1/models")
async def list_combined_models() -> JSONResponse:
    client = shared_http_client
    if client is None:
        raise HTTPException(status_code=503, detail="Router HTTP client is not ready")
    active_backends = [
        cfg for cfg in BACKENDS.values()
        if cfg.gpu_group is None or cfg.gpu_group == current_gpu_group
    ]
    seen: dict[str, dict] = {}
    for cfg in active_backends:
        try:
            response = await client.get(f"{cfg.url}/v1/models", timeout=10.0)
            if response.status_code != 200:
                continue
            payload = response.json()
            for item in _parse_loaded_model_names(payload):
                seen[item] = {"id": item, "object": "model"}
            for item in payload.get("data", []) if isinstance(payload, dict) else []:
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    seen[item["id"]] = item
        except (httpx.HTTPError, ValueError):
            continue
    return JSONResponse({"object": "list", "data": list(seen.values())})


@app.get("/health")
async def router_health() -> JSONResponse:
    healthy = current_gpu_group not in {"unhealthy", "switching"} and shared_http_client is not None
    payload = {
        "status": "ok" if healthy else "degraded",
        "current_gpu_group": current_gpu_group or "unloaded",
        "persistent_gpu_group": _resolve_persistent_gpu_group(),
        "active_gpu_requests": active_gpu_requests,
        "queued_gpu_requests": _queued_gpu_requests(),
    }
    return JSONResponse(payload, status_code=200 if healthy else 503)


@app.get("/queue")
async def list_gpu_queue() -> dict:
    now = time.monotonic()
    return {
        "max_pending_requests": MAX_PENDING_GPU_REQUESTS,
        "queue_timeout_seconds": GPU_QUEUE_TIMEOUT_SECONDS,
        "active_gpu_requests": active_gpu_requests,
        "groups": {
            group: {
                "queued": len(queue),
                "oldest_wait_seconds": round(now - queue[0].enqueued_at, 1) if queue else 0.0,
            }
            for group, queue in gpu_queues.items()
        },
    }


@app.get("/endpoints")
@app.get("/v1/endpoints")
async def list_supported_endpoints() -> dict:
    idle_seconds = time.monotonic() - last_gpu_activity_at
    persistent_group = _resolve_persistent_gpu_group()
    remaining_idle = (
        max(0.0, round(IDLE_TIMEOUT_SECONDS - idle_seconds, 1))
        if IDLE_TIMEOUT_SECONDS > 0
        and current_gpu_group not in {None, "unloaded", "unhealthy", "switching", persistent_group}
        and active_gpu_requests == 0
        and _queued_gpu_requests() == 0
        else None
    )
    return {
        "status": "degraded" if current_gpu_group in {"unhealthy", "switching"} else "online",
        "current_gpu_group": current_gpu_group or "unloaded",
        "persistent_gpu_group": persistent_group,
        "active_gpu_requests": active_gpu_requests,
        "queued_gpu_requests": _queued_gpu_requests(),
        "queue_capacity": MAX_PENDING_GPU_REQUESTS,
        "queue_timeout_seconds": GPU_QUEUE_TIMEOUT_SECONDS,
        "pending_switches": pending_switches,
        "default_restore_pending": restore_task is not None and not restore_task.done(),
        "idle_timeout_minutes": IDLE_TIMEOUT_MINUTES,
        "seconds_until_temporary_group_unload": remaining_idle,
        "measured_vram_mb": dict(measured_vram_mb),
        "backends": {
            backend_id: {
                "url": cfg.url,
                "service": cfg.service,
                "gpu_group": cfg.gpu_group,
                "max_concurrency": cfg.max_concurrency,
                "max_loaded_models": cfg.max_loaded_models,
                "supports_model_lifecycle": cfg.supports_model_lifecycle,
                "persistent": cfg.persistent,
                "active_requests": active_requests_by_backend[backend_id],
                "active": cfg.gpu_group is None or cfg.gpu_group == current_gpu_group,
                "lru_models": {
                    name: {
                        "vram_mb": entry.vram_mb,
                        "persistent": entry.persistent,
                        "in_flight": entry.in_flight,
                        "last_used_at": entry.last_used_at,
                    }
                    for name, entry in lru_tables.get(backend_id, {}).items()
                },
            }
            for backend_id, cfg in BACKENDS.items()
        },
        "registered_models": {
            name: {
                "backend_id": cfg.backend_id,
                "preload": cfg.preload or cfg.persistent,
                "persistent": cfg.persistent,
                "default_target": cfg.default_target,
            }
            for name, cfg in MODELS.items()
        },
    }


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
)
async def route_registered_backend(request: Request, path: str) -> Response:
    backend_id, model_name = await resolve_request_target(request)
    cfg = BACKENDS[backend_id]
    if not cfg.supports_model_lifecycle and request.method == "POST" and request.url.path.endswith("/v1/img_gen"):
        raise HTTPException(
            status_code=501,
            detail="Asynchronous image jobs are disabled because their GPU lifetime cannot be tracked",
        )
    return await proxy_request(backend_id, model_name, request)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000, workers=1)
