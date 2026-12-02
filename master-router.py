import asyncio
import json
import os
import time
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
    gpu_group: str | None  # "llama", "sd", or None (always-on CPU, never evicts/unloads VRAM)
    max_concurrency: int = 1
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
	request_timeout=300.0,
    ),
    "sd_server": BackendConfig(
        url="http://127.0.0.1:8083",
        service="sd-server",
        gpu_group="sd",
        max_concurrency=1,
        health_endpoints=("/health", "/v1/models", "/sdapi/v1/sd-models"),
        startup_timeout=240,
        request_timeout=900.0,
    ),
}

# Explicit model -> backend_id mapping.
# Any llama.cpp model not listed here defaults to DEFAULT_LLAMA_BACKEND ("llama_main").
MODELS: dict[str, str] = {
    # CPU retrieval & reranking models (port 8082)
    "bge-m3": "llama_rag",
    "bge-reranker-v2-m3": "llama_rag",
    # Decision models (assign to "llama_main" on 8080 for GPU, or "llama_rag" on 8082 if CPU-pinned)
    "d1-omni-2b": "llama_pair",
    # Small/secondary models
    "gemma-4-e4b": "llama_main",
    "qwen-3.5-9b-vision": "llama_pair",
}

DEFAULT_LLAMA_BACKEND = "llama_main"
SD_BACKEND = "sd_server"

# Automatically unload GPU models after N minutes of inactivity (0 = disabled)
IDLE_TIMEOUT_MINUTES = float(os.getenv("GPU_IDLE_TIMEOUT_MINUTES", "15"))
IDLE_TIMEOUT_SECONDS = IDLE_TIMEOUT_MINUTES * 60.0
IDLE_CHECK_INTERVAL_SECONDS = 15.0

HOP_BY_HOP_HEADERS = {
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
}


# ================= CONCURRENCY & GPU STATE MANAGEMENT =================
current_gpu_group: str | None = None  # "llama", "sd", or "unloaded"
active_gpu_requests = 0
pending_switches = 0
last_gpu_activity_at = time.monotonic()
state_condition = asyncio.Condition()


def services_for_gpu_group(group: str) -> list[str]:
    return [cfg.service for cfg in BACKENDS.values() if cfg.gpu_group == group]


def all_gpu_services() -> list[str]:
    return [cfg.service for cfg in BACKENDS.values() if cfg.gpu_group is not None]


async def run_systemctl(command: str, *services: str) -> tuple[bool, str]:
    """Executes a systemctl command asynchronously."""
    if not services:
        return True, ""
    cmd = ["systemctl", command, *services]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        err = stderr.decode().strip()
        print(f"[Router Error] {' '.join(cmd)} failed: {err}")
        return False, err
    return True, stdout.decode().strip()


async def detect_initial_gpu_group() -> str:
    """Detects already-running GPU systemd services on router startup."""
    for group in ("llama", "sd"):
        svcs = services_for_gpu_group(group)
        if svcs:
            ok, _ = await run_systemctl("is-active", "--quiet", svcs[0])
            if ok:
                return group
    return "unloaded"


async def check_health(cfg: BackendConfig) -> bool:
    """Polls backend endpoints until at least one responds with HTTP 200 OK."""
    start = time.time()
    async with httpx.AsyncClient() as client:
        while time.time() - start < cfg.startup_timeout:
            for endpoint in cfg.health_endpoints:
                try:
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
    async with httpx.AsyncClient(timeout=2.0) as client:
        try:
            res = await client.get(f"{cfg.url}/health")
            if res.status_code == 200:
                return
        except Exception:
            pass

    async with cfg.boot_lock:
        async with httpx.AsyncClient(timeout=2.0) as client:
            try:
                res = await client.get(f"{cfg.url}/health")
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


async def _switch_gpu_group(target_group: str):
    global current_gpu_group
    if current_gpu_group == target_group:
        return

    other_services = [
        cfg.service
        for cfg in BACKENDS.values()
        if cfg.gpu_group is not None and cfg.gpu_group != target_group
    ]
    target_backends = [
        (bid, cfg) for bid, cfg in BACKENDS.items() if cfg.gpu_group == target_group
    ]

    print(f"[Router] Switching GPU group to '{target_group}'...")
    if other_services:
        await run_systemctl("stop", *other_services)
        await asyncio.sleep(1.5)

    target_services = [cfg.service for _, cfg in target_backends]
    ok, err = await run_systemctl("start", *target_services)
    if not ok:
        raise HTTPException(status_code=500, detail=f"Failed to start GPU group '{target_group}': {err}")

    results = await asyncio.gather(*(check_health(cfg) for _, cfg in target_backends))
    if not all(results):
        failed = [bid for (bid, _), healthy in zip(target_backends, results) if not healthy]
        raise HTTPException(status_code=500, detail=f"Health check failed for backends: {failed}")

    current_gpu_group = target_group
    print(f"[Router] GPU group '{target_group}' active.")


async def unload_all_gpu_models(only_if_idle: bool = False) -> bool:
    """Stops all GPU-grouped services while leaving CPU backends running."""
    global current_gpu_group, pending_switches
    async with state_condition:
        if only_if_idle:
            idle_elapsed = time.monotonic() - last_gpu_activity_at
            if (
                current_gpu_group in (None, "unloaded")
                or active_gpu_requests > 0
                or pending_switches > 0
                or idle_elapsed < IDLE_TIMEOUT_SECONDS
            ):
                return False

        pending_switches += 1
        try:
            await state_condition.wait_for(lambda: active_gpu_requests == 0)
            if only_if_idle:
                idle_elapsed = time.monotonic() - last_gpu_activity_at
                if current_gpu_group in (None, "unloaded") or idle_elapsed < IDLE_TIMEOUT_SECONDS:
                    return False

            print("[Router] Unloading GPU backends and releasing VRAM...")
            await run_systemctl("stop", *all_gpu_services())
            current_gpu_group = "unloaded"
            print("[Router] VRAM completely freed.")
            return True
        finally:
            pending_switches -= 1
            state_condition.notify_all()


async def idle_watchdog_loop():
    """Background loop that unloads GPU backends after IDLE_TIMEOUT_SECONDS of inactivity."""
    if IDLE_TIMEOUT_SECONDS <= 0:
        print("[Router] Idle VRAM auto-unload disabled.")
        return

    print(f"[Router] Idle VRAM auto-unload enabled: {IDLE_TIMEOUT_MINUTES:g} min(s).")
    while True:
        await asyncio.sleep(IDLE_CHECK_INTERVAL_SECONDS)
        try:
            if (
                current_gpu_group not in (None, "unloaded")
                and active_gpu_requests == 0
                and pending_switches == 0
                and (time.monotonic() - last_gpu_activity_at) >= IDLE_TIMEOUT_SECONDS
            ):
                print(f"[Router] GPU idle for >= {IDLE_TIMEOUT_MINUTES:g} min(s); triggering auto-unload...")
                await unload_all_gpu_models(only_if_idle=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[Router Error] Idle watchdog exception: {exc}")


@asynccontextmanager
async def acquire_backend(backend_id: str):
    """Acquires either a CPU backend (no GPU lock) or an exclusive GPU group + backend semaphore."""
    global active_gpu_requests, pending_switches, last_gpu_activity_at
    cfg = BACKENDS[backend_id]

    if cfg.gpu_group is None:
        await ensure_cpu_backend_ready(backend_id)
        async with cfg.sem:
            yield cfg
        return

    async with state_condition:
        last_gpu_activity_at = time.monotonic()
        while True:
            if current_gpu_group == cfg.gpu_group and pending_switches == 0:
                break

            if current_gpu_group != cfg.gpu_group:
                pending_switches += 1
                try:
                    await state_condition.wait_for(lambda: active_gpu_requests == 0)
                    if current_gpu_group != cfg.gpu_group:
                        await _switch_gpu_group(cfg.gpu_group)
                finally:
                    pending_switches -= 1
                    state_condition.notify_all()
            else:
                await state_condition.wait_for(lambda: pending_switches == 0)

        active_gpu_requests += 1
        last_gpu_activity_at = time.monotonic()

    try:
        async with cfg.sem:
            yield cfg
    finally:
        async with state_condition:
            active_gpu_requests -= 1
            last_gpu_activity_at = time.monotonic()
            if active_gpu_requests == 0:
                state_condition.notify_all()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global current_gpu_group, last_gpu_activity_at
    current_gpu_group = await detect_initial_gpu_group()
    last_gpu_activity_at = time.monotonic()
    print(f"[Router] Initialized. Detected GPU group: {current_gpu_group}")

    for bid, cfg in BACKENDS.items():
        if cfg.gpu_group is None:
            asyncio.create_task(ensure_cpu_backend_ready(bid))

    watchdog_task = asyncio.create_task(idle_watchdog_loop())
    try:
        yield
    finally:
        watchdog_task.cancel()
        try:
            await watchdog_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Registry-Driven Unified Master Router", lifespan=lifespan)


# ================= MODEL RESOLUTION & PROXY ENGINE =================
async def resolve_llama_backend_id(request: Request) -> str:
    """Resolves a llama.cpp request's 'model' field against MODELS, defaulting to DEFAULT_LLAMA_BACKEND."""
    model_name = request.query_params.get("model")
    if not model_name and request.method in ("POST", "PUT"):
        body = await request.body()
        if body:
            try:
                data = json.loads(body)
                if isinstance(data, dict):
                    model_name = data.get("model")
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass

    return MODELS.get(model_name, DEFAULT_LLAMA_BACKEND) if model_name else DEFAULT_LLAMA_BACKEND


def filter_headers(headers) -> dict:
    return {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP_HEADERS}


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
    headers = filter_headers(request.headers)

    async with httpx.AsyncClient(timeout=timeout_override or cfg.request_timeout) as client:
        try:
            response = await client.request(
                method=request.method,
                url=url,
                headers=headers,
                content=body,
            )
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Backend unreachable ({cfg.url}) [{type(exc).__name__}]: {exc}",
            )

        return Response(
            content=response.content,
            status_code=response.status_code,
            headers=filter_headers(response.headers),
        )


# ================= LIFECYCLE ENDPOINTS =================
@app.api_route("/v1/models/unload", methods=["POST"])
@app.api_route("/models/unload", methods=["POST"])
async def handle_manual_unload(request: Request):
    model_name = request.query_params.get("model")
    if not model_name:
        body = await request.body()
        if body:
            try:
                data = json.loads(body)
                if isinstance(data, dict):
                    model_name = data.get("model")
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass

    # Single-model unload (only if its GPU group is currently active; no-op if already stopped)
    if model_name:
        backend_id = MODELS.get(model_name, DEFAULT_LLAMA_BACKEND)
        cfg = BACKENDS[backend_id]
        if cfg.gpu_group is not None and current_gpu_group != cfg.gpu_group:
            return {
                "status": "skipped",
                "message": f"Backend '{backend_id}' is not active (current_gpu_group='{current_gpu_group}').",
            }
        async with acquire_backend(backend_id) as active_cfg:
            return await proxy_request(active_cfg, request, timeout_override=60.0, path_override="/models/unload")

    # Empty body -> unload all GPU services and release all VRAM
    await unload_all_gpu_models(only_if_idle=False)
    return {"status": "success", "message": "All GPU backends offloaded from VRAM (CPU backends retained)."}

@app.api_route("/v1/models/load", methods=["POST"])
@app.api_route("/models/load", methods=["POST"])
async def handle_model_load(request: Request):
    backend_id = await resolve_llama_backend_id(request)
    async with acquire_backend(backend_id) as cfg:
        return await proxy_request(cfg, request, timeout_override=180.0, path_override="/models/load")


# ================= STABLE DIFFUSION.CPP ENDPOINTS =================
@app.api_route("/v1/images/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
@app.api_route("/v1/videos/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
@app.api_route("/sdapi/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
@app.api_route("/sdcpp/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def route_sd_all(request: Request):
    async with acquire_backend(SD_BACKEND) as cfg:
        return await proxy_request(cfg, request)


# ================= COMBINED MODEL DISCOVERY =================
@app.get("/models")
@app.get("/v1/models")
async def list_combined_models():
    """Aggregates models from the active GPU group plus all always-on CPU backends."""
    target_group = "sd" if current_gpu_group == "sd" else "llama"
    active_backends = [
        bid for bid, cfg in BACKENDS.items() if cfg.gpu_group in (target_group, None)
    ]

    # Ensure target GPU group and CPU backends are ready
    gpu_backends = [bid for bid in active_backends if BACKENDS[bid].gpu_group == target_group]
    cpu_backends = [bid for bid in active_backends if BACKENDS[bid].gpu_group is None]

    await asyncio.gather(*(ensure_cpu_backend_ready(bid) for bid in cpu_backends))

    async with acquire_backend(gpu_backends[0]):
        seen = {}
        async with httpx.AsyncClient(timeout=10.0) as client:
            for bid in active_backends:
                cfg = BACKENDS[bid]
                try:
                    res = await client.get(f"{cfg.url}/v1/models")
                    if res.status_code == 200:
                        for item in res.json().get("data", []):
                            seen[item["id"]] = item
                except Exception:
                    pass
        return JSONResponse({"object": "list", "data": list(seen.values())})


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
    backend_id = await resolve_llama_backend_id(request)
    async with acquire_backend(backend_id) as cfg:
        return await proxy_request(cfg, request)


# ================= DISCOVERY / ENDPOINT CATALOG =================
@app.get("/endpoints", summary="Catalog of backends, registered models, and router state")
@app.get("/v1/endpoints", summary="Catalog of backends, registered models, and router state")
async def list_supported_endpoints():
    idle_seconds = round(time.monotonic() - last_gpu_activity_at, 1)
    remaining_idle = (
        max(0.0, round(IDLE_TIMEOUT_SECONDS - idle_seconds, 1))
        if IDLE_TIMEOUT_SECONDS > 0 and current_gpu_group not in (None, "unloaded") and active_gpu_requests == 0
        else None
    )
    return {
        "status": "online",
        "current_gpu_group": current_gpu_group or "unloaded",
        "active_gpu_requests": active_gpu_requests,
        "pending_switches": pending_switches,
        "idle_timeout_minutes": IDLE_TIMEOUT_MINUTES,
        "seconds_until_idle_unload": remaining_idle,
        "default_llama_backend": DEFAULT_LLAMA_BACKEND,
        "backends": {
            bid: {
                "url": cfg.url,
                "service": cfg.service,
                "gpu_group": cfg.gpu_group or "cpu_always_on",
                "max_concurrency": cfg.max_concurrency,
                "active": cfg.gpu_group in (current_gpu_group, None),
            }
            for bid, cfg in BACKENDS.items()
        },
        "registered_models": MODELS,
    }
