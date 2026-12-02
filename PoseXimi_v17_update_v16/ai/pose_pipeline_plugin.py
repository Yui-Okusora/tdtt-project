import asyncio
import base64
import io
import json
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import psycopg
from fastapi import APIRouter, FastAPI, File, Form, HTTPException, UploadFile
from pgvector import Vector
from pgvector.psycopg import register_vector_async
from PIL import Image, UnidentifiedImageError
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel


def _load_env_file(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" in line:
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _load_env_fallback(env_path: str = "/root/.env") -> None:
    project_env = Path(__file__).resolve().parents[2] / ".env"
    _load_env_file(project_env)
    _load_env_file(Path(env_path))


_load_env_fallback()


@dataclass
class PosePipelineConfig:
    router_url: str = os.getenv("ROUTER_URL", "http://127.0.0.1:8000")
    db_dsn: str = os.getenv("DB_DSN") or os.getenv("DATABASE_URL") or "postgresql://poseximi:poseximi@127.0.0.1:5432/poseximi"
    db_pool_min_size: int = int(os.getenv("DB_POOL_MIN_SIZE", "1"))
    db_pool_max_size: int = int(os.getenv("DB_POOL_MAX_SIZE", "10"))
    sys1_model: str = os.getenv("SYS1_MODEL", "d1-omni-2b")
    vlm_model: str = os.getenv("VLM_MODEL", "qwen-3.5-9b-vision")
    embed_model: str = os.getenv("EMBED_MODEL", "bge-m3")
    rerank_model: str = os.getenv("RERANK_MODEL", "bge-reranker-v2-m3")
    rewarm_after_preview: bool = os.getenv("REWARM_AFTER_GEN", "true").lower() in ("1", "true", "yes")
    default_top_k: int = int(os.getenv("POSE_TOP_K", "5"))
    similarity_pass_threshold: float = float(os.getenv("SIMILARITY_PASS_THRESHOLD", "70.0"))
    # D1-Omni image-token count depends on its tokenizer. Start small; retry smaller on overflow.
    similarity_max_edge: int = max(96, min(224, int(os.getenv("SIMILARITY_MODEL_MAX_EDGE", "192"))))
    similarity_retry_edge: int = max(64, min(128, int(os.getenv("SIMILARITY_RETRY_MAX_EDGE", "128"))))


config = PosePipelineConfig()

DB_SUPPORTS = {"lying", "seated", "leaning", "airborne", "ground"}
SUPPORT_ALIASES = {
    "sofa": "seated",
    "couch": "seated",
    "chair": "seated",
    "bench": "seated",
    "bed": "lying",
    "wall": "leaning",
    "railing": "leaning",
    "floor": "ground",
    "stairs": "ground",
}

_http_client: httpx.AsyncClient | None = None
_db_pool: AsyncConnectionPool | None = None
_db_pool_lock = asyncio.Lock()
_background_tasks: set[asyncio.Task] = set()
_model_warmup_lock = asyncio.Lock()
_model_warmup_task: asyncio.Task | None = None
_model_warmup_state: dict[str, Any] = {"status": "idle", "completed_at": None, "error": None}


# ==============================================================================
# Pydantic Schemas (OpenAPI / Frontend Contract)
# ==============================================================================



class ImageValidationResponse(BaseModel):
    valid: bool
    usability_score: float
    issues: list[str]

class PoseCandidateOut(BaseModel):
    filename: str
    relevance_score: float | None = None
    metadata: dict[str, Any]
    preview_b64: str | None = None


class Stage1CandidatesResponse(BaseModel):
    validation: dict[str, Any]
    analysis: dict[str, Any]
    candidate_poses: list[PoseCandidateOut]
    timings_sec: dict[str, float]


class Stage2PreviewResponse(BaseModel):
    selected_pose_filename: str
    fabricated_prompt: str
    timings_sec: dict[str, float]
    image_b64: str


class SimilarityBreakdown(BaseModel):
    pose_alignment: float
    framing_and_angle: float
    scene_and_background: float
    overall_visual_match: float


class CaptureSimilarityResponse(BaseModel):
    similarity_score: float  # 0.0 - 100.0
    passed: bool
    threshold: float
    breakdown: SimilarityBreakdown
    raw_answers: dict[str, Any]
    timings_sec: dict[str, float]


# ==============================================================================
# Shared Client, DB Pool & VRAM Lifecycle Helpers
# ==============================================================================


def get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=900.0)
    return _http_client


def set_shared_http_client(client: httpx.AsyncClient) -> None:
    """Optional: inject your existing app's httpx.AsyncClient."""
    global _http_client
    _http_client = client


async def _configure_db_connection(conn: psycopg.AsyncConnection) -> None:
    await register_vector_async(conn)


async def get_db_pool() -> AsyncConnectionPool:
    """Lazily initializes and returns the shared PostgreSQL async connection pool."""
    global _db_pool
    if _db_pool is not None:
        return _db_pool

    async with _db_pool_lock:
        if _db_pool is None:
            pool = AsyncConnectionPool(
                conninfo=config.db_dsn,
                min_size=config.db_pool_min_size,
                max_size=config.db_pool_max_size,
                open=False,
                configure=_configure_db_connection,
            )
            await pool.open(wait=True)
            _db_pool = pool
    return _db_pool


async def close_db_pool() -> None:
    global _db_pool
    async with _db_pool_lock:
        if _db_pool is not None:
            await _db_pool.close()
            _db_pool = None


def _raise_with_detail(res: httpx.Response, step: str) -> None:
    if res.is_error:
        raise HTTPException(
            status_code=502,
            detail=f"[{step}] Router {res.status_code} at {res.request.url}: {res.text}",
        )


async def preload_llama_model(client: httpx.AsyncClient, model_name: str) -> bool:
    t0 = time.perf_counter()
    try:
        res = await client.post(
            f"{config.router_url}/v1/models/load",
            json={"model": model_name},
            timeout=180.0,
        )
        elapsed = round(time.perf_counter() - t0, 2)
        if res.is_error:
            print(f"[PosePlugin Warn] Preload {model_name} failed ({res.status_code}, {elapsed}s)", flush=True)
            return False
        print(f"[PosePlugin] Loaded {model_name} ({elapsed}s)", flush=True)
        return True
    except Exception as exc:
        print(f"[PosePlugin Warn] Preload {model_name} error: {exc}", flush=True)
        return False


async def rewarm_vlm_stack(client: httpx.AsyncClient | None = None) -> None:
    """Load the SYS1 + VLM pair, serialized to prevent competing router load operations."""
    http = client or get_http_client()
    async with _model_warmup_lock:
        _model_warmup_state.update(status="warming", error=None)
        try:
            if not await preload_llama_model(http, config.sys1_model):
                raise RuntimeError(f"Unable to preload {config.sys1_model}")
            # Similarity only needs SYS1; a failing VLM preload should not block Stage 3.
            vlm_ready = await preload_llama_model(http, config.vlm_model)
            _model_warmup_state.update(
                status="ready" if vlm_ready else "partial",
                completed_at=time.time(),
                error=None if vlm_ready else f"Could not preload optional VLM {config.vlm_model}",
            )
        except Exception as exc:
            _model_warmup_state.update(status="failed", error=str(exc))
            raise


def _schedule_background(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    def _done(done: asyncio.Task) -> None:
        _background_tasks.discard(done)
        if not done.cancelled():
            error = done.exception()
            if error:
                print(f"[PosePlugin Warn] Async warmup failed: {error}", flush=True)
    task.add_done_callback(_done)
    return task


def schedule_model_warmup(client: httpx.AsyncClient | None = None) -> asyncio.Task:
    """Schedule at service startup and immediately after image generation completes."""
    global _model_warmup_task
    _model_warmup_task = _schedule_background(rewarm_vlm_stack(client))
    return _model_warmup_task


async def wait_for_model_warmup() -> float:
    """Do not run SYS1 inference while its background load is unfinished."""
    task = _model_warmup_task or schedule_model_warmup()
    start = time.perf_counter()
    try:
        await task
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"AI model warmup failed: {exc}") from exc
    return round(time.perf_counter() - start, 3)


async def drain_background_tasks() -> None:
    if _background_tasks:
        await asyncio.gather(*list(_background_tasks), return_exceptions=True)


async def startup_warmup(warm_vlm: bool = True) -> None:
    """Call from your existing FastAPI startup/lifespan hook."""
    client = get_http_client()
    await get_db_pool()
    if warm_vlm:
        schedule_model_warmup(client)


async def shutdown_cleanup() -> None:
    """Call from your existing FastAPI shutdown/lifespan hook."""
    await drain_background_tasks()
    await close_db_pool()
    global _http_client
    if _http_client is not None and not _http_client.is_closed:
        await _http_client.aclose()
        _http_client = None


# ==============================================================================
# Image & Prompt Utilities (Offloaded to Worker Threads via asyncio.to_thread)
# ==============================================================================


def normalize_to_jpeg_bytes(raw_bytes: bytes, quality: int = 92, max_edge: int | None = None) -> bytes:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            if max_edge and max(rgb.size) > max_edge:
                rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality)
            return buf.getvalue()
    except (UnidentifiedImageError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid or corrupted image file: {exc}") from exc


def compute_target_size(img_bytes: bytes, max_edge: int = 1024) -> str:
    with Image.open(io.BytesIO(img_bytes)) as img:
        w, h = img.size
    scale = max_edge / max(w, h)
    new_w = max(64, round((w * scale) / 64) * 64)
    new_h = max(64, round((h * scale) / 64) * 64)
    return f"{new_w}x{new_h}"


def _prepare_stage1_images(bg_bytes: bytes, subj_bytes: bytes) -> tuple[str, str, str, str]:
    sys1_bg = base64.b64encode(normalize_to_jpeg_bytes(bg_bytes, quality=85, max_edge=128)).decode()
    sys1_subj = base64.b64encode(normalize_to_jpeg_bytes(subj_bytes, quality=85, max_edge=128)).decode()
    vlm_bg = base64.b64encode(normalize_to_jpeg_bytes(bg_bytes, quality=90, max_edge=768)).decode()
    vlm_subj = base64.b64encode(normalize_to_jpeg_bytes(subj_bytes, quality=90, max_edge=768)).decode()
    return sys1_bg, sys1_subj, vlm_bg, vlm_subj


def _prepare_vlm_images(bg_bytes: bytes, subj_bytes: bytes) -> tuple[str, str]:
    vlm_bg = base64.b64encode(normalize_to_jpeg_bytes(bg_bytes, quality=90, max_edge=768)).decode()
    vlm_subj = base64.b64encode(normalize_to_jpeg_bytes(subj_bytes, quality=90, max_edge=768)).decode()
    return vlm_bg, vlm_subj


def _prepare_stage2_images(
    bg_bytes: bytes,
    subj_bytes: bytes,
    pose_image_path: str,
    max_edge: int,
) -> tuple[bytes, bytes, bytes, str]:
    try:
        with open(pose_image_path, "rb") as f:
            pose_raw = f.read()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Pose template image unreadable on disk: {exc}") from exc

    bg_jpg = normalize_to_jpeg_bytes(bg_bytes, quality=92, max_edge=max_edge)
    subj_jpg = normalize_to_jpeg_bytes(subj_bytes, quality=92, max_edge=max_edge)
    pose_jpg = normalize_to_jpeg_bytes(pose_raw, quality=92, max_edge=max_edge)
    target_size = compute_target_size(bg_jpg, max_edge=max_edge)
    return bg_jpg, subj_jpg, pose_jpg, target_size


def _prepare_similarity_images(
    preview_bytes: bytes, captured_bytes: bytes, max_edge: int | None = None
) -> tuple[str, str]:
    """Normalize the TWO D1 inputs before base64 encoding; originals remain untouched."""
    edge = max_edge or config.similarity_max_edge
    prev_b64 = base64.b64encode(normalize_to_jpeg_bytes(preview_bytes, quality=78, max_edge=edge)).decode()
    cap_b64 = base64.b64encode(normalize_to_jpeg_bytes(captured_bytes, quality=78, max_edge=edge)).decode()
    return prev_b64, cap_b64


def _is_context_overflow(response: httpx.Response) -> bool:
    if response.status_code not in (400, 413, 422, 500, 502):
        return False
    detail = response.text.lower()
    return any(term in detail for term in (
        "too large to process", "physical batch size", "input tokens", "context size exceeded",
        "context window", "tokens is too large",
    ))


def _encode_pose_thumbnail_b64(image_path: str, max_edge: int = 512) -> str | None:
    try:
        with open(image_path, "rb") as f:
            raw = f.read()
        thumb = normalize_to_jpeg_bytes(raw, quality=82, max_edge=max_edge)
        return base64.b64encode(thumb).decode()
    except Exception:
        return None


def _bind_subject_tokens(text: str, subject_descs: list[str]) -> str:
    def repl(match: re.Match) -> str:
        idx = int(match.group(1)) - 1
        if 0 <= idx < len(subject_descs):
            return subject_descs[idx]
        return f"person {idx + 1}"

    return re.sub(r"\{subject_(\d+)\}", repl, text or "").strip()


def _clean_subject_desc(desc: str) -> str:
    text = desc.strip().rstrip(".")
    return re.sub(r"^(?:A|An|The)\s+", lambda m: m.group(0).lower(), text)


def _strip_pose_location_bias(pose_text: str) -> str:
    cleaned = re.sub(
        r"\b(?:on the (?:left|right)|centered in frame|in the (?:foreground|background|center)|seated at a table)\b,?\s*",
        "",
        pose_text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s{2,}", " ", cleaned).strip(" ,.")


def build_qwen_prompt(analysis: dict, pose_json: dict, target_style: str | None = None) -> str:
    subject_descs = analysis.get("subject_descs") or ["the person from Picture 2"]
    pose_text_raw = " ".join(
        filter(None, [pose_json.get("group_prompt") or "", *(pose_json.get("poses") or [])])
    )

    hands_occupied = bool(
        re.search(r"\b(pocket|pockets|crossed|clasped|behind back|leaning)\b", pose_text_raw, re.I)
    )
    cleaned_subjects = [
        re.sub(r",?\s*\b(?:holding|carrying)\b[^,;.]*", "", desc, flags=re.I).strip(" ,")
        if hands_occupied
        else desc
        for desc in subject_descs
    ]

    bound_poses = [
        _strip_pose_location_bias(_bind_subject_tokens(p, cleaned_subjects))
        for p in pose_json.get("poses", [])
    ]
    bound_group = _strip_pose_location_bias(
        _bind_subject_tokens(pose_json.get("group_prompt") or "", cleaned_subjects)
    )

    subjects_block = "; ".join(cleaned_subjects)
    pose_block = " ".join(filter(None, [bound_group, *bound_poses])).strip()

    shot_label = str(pose_json.get("shot", "full body")).replace("_", " ")
    angle_label = str(pose_json.get("angle", "eye level")).replace("_", " ")
    style_clause = f" Overall mood and pose style: {target_style}." if target_style else ""

    pose_support = (pose_json.get("support") or "ground").lower()
    placement_hint = (analysis.get("placement_hint") or "").strip().rstrip(".")

    support_keywords = {
        "seated": ("seat", "seated", "sitting", "sofa", "couch", "chair", "bench", "stool"),
        "lying": ("lying", "lie", "bed", "reclining", "mattress"),
        "leaning": ("lean", "leaning", "wall", "railing", "counter", "pillar"),
        "ground": ("stand", "standing", "floor", "ground", "walk", "walking"),
    }
    hint_lower = placement_hint.lower()
    conflicting_keywords = [
        kw
        for sup, kws in support_keywords.items()
        if sup != pose_support
        for kw in kws
    ]
    has_conflict = any(re.search(rf"\b{re.escape(kw)}\b", hint_lower) for kw in conflicting_keywords)
    hint_suffix = f" ({placement_hint})" if (placement_hint and not has_conflict) else ""

    if pose_support == "seated":
        placement_clause = (
            f"Seat the subject naturally on the existing seating in Picture 1{hint_suffix} "
            f"with realistic cushion compression and contact shadows."
        )
    elif pose_support == "lying":
        placement_clause = (
            f"Position the subject lying naturally on the existing surface in Picture 1{hint_suffix} "
            f"with realistic contact shadows."
        )
    elif pose_support == "leaning":
        placement_clause = (
            f"Position the subject leaning naturally against an existing surface in Picture 1{hint_suffix} "
            f"with realistic contact shadows."
        )
    else:
        placement_clause = (
            f"Place the subject standing naturally on the open floor in Picture 1{hint_suffix} "
            f"without standing on or altering furniture."
        )

    return (
        f"Composite {subjects_block} from Picture 2 into Picture 1 "
        f"({analysis.get('bg_desc', 'natural environment')}). "
        f"Strictly preserve Picture 1's exact background, furniture, sofas, tables, architecture, and sharpness "
        f"without removing, altering, flattening, or blurring anything in Picture 1. "
        f"Transfer ONLY the body posture and limb positions from Picture 3 "
        f"(framing: {shot_label}, camera angle: {angle_label}; {pose_block}), "
        f"ignoring Picture 3's clothing, hair, shoes, props, and background.{style_clause} "
        f"Strictly preserve Picture 2's exact identity, face, hair, outfit, footwear, and headwear. "
        f"{placement_clause} Match lighting, shadows, scale, and perspective."
    )


# ==============================================================================
# STAGE 1: Steps 1, 2, 3 (Validate -> Analyze -> Retrieve Pose Candidates)
# ==============================================================================


def _parse_vlm_json(content: str, forced_count: int | None = None) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        raise HTTPException(status_code=502, detail=f"[vlm] Non-JSON response: {content[:400]}")

    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"[vlm] JSON decode error ({exc}): {match.group(0)[:400]}",
        ) from exc

    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="[vlm] Expected JSON object from VLM.")

    try:
        raw_count = int(data.get("subject_count", 1))
    except (TypeError, ValueError):
        raw_count = 1
    inferred_count = max(1, min(4, raw_count))
    final_count = forced_count if forced_count is not None else inferred_count
    data["subject_count"] = final_count

    raw_descs = data.get("subject_descs") or []
    if not isinstance(raw_descs, list):
        raw_descs = [str(raw_descs)]
    descs = [_clean_subject_desc(d if isinstance(d, str) else json.dumps(d)) for d in raw_descs]
    while len(descs) < final_count:
        descs.append(f"person {len(descs) + 1} from Picture 2")
    data["subject_descs"] = descs[:final_count]
    data["placement_hint"] = (data.get("placement_hint") or "").strip().rstrip(".")
    return data


async def validate_inputs(client: httpx.AsyncClient, bg_b64: str, subj_b64: str) -> dict:
    payload = {
        "model": config.sys1_model,
        "state": [
            {"type": "text", "text": "Image 1 (background scene):"},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{bg_b64}"}},
            {"type": "text", "text": "Image 2 (subject reference):"},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{subj_b64}"}},
        ],
        "questions": {
            "bg_valid": {
                "type": "choice",
                "instructions": "Is Image 1 a valid, uncorrupted photograph?",
                "criteria": {
                    "yes": "Valid, uncorrupted photograph",
                    "no": "Corrupted, blank, or invalid image",
                },
            },
            "subj_valid": {
                "type": "choice",
                "instructions": "Is Image 2 a valid, uncorrupted photograph?",
                "criteria": {
                    "yes": "Valid, uncorrupted photograph",
                    "no": "Corrupted, blank, or invalid image",
                },
            },
            "bg_usability": {
                "type": "score",
                "instructions": "Rate how usable Image 1 is as a background scene for placing a person.",
                "criteria": [
                    "Unusable, corrupted, or no space for a subject",
                    "Cluttered or poor lighting",
                    "Usable background with clear floor or surface space",
                    "Clean scene with ideal lighting and placement space",
                ],
            },
            "subject_usability": {
                "type": "score",
                "instructions": "Rate how clear and usable Image 2 is as a subject reference.",
                "criteria": [
                    "No visible person or corrupted image",
                    "Severely occluded or blurry",
                    "Clear person with minor issues",
                    "Sharp, unobstructed view of face and outfit",
                ],
            },
        },
    }
    res = await client.post(f"{config.router_url}/v1/systemone", json=payload, timeout=180.0)
    _raise_with_detail(res, "systemone")
    answers = res.json().get("answers", {})

    if (
        answers.get("bg_valid", {}).get("choice") == "no"
        or answers.get("subj_valid", {}).get("choice") == "no"
        or answers.get("bg_usability", {}).get("score", 2.0) < 1.0
        or answers.get("subject_usability", {}).get("score", 2.0) < 1.0
    ):
        raise HTTPException(
            status_code=422,
            detail={"message": "Input images failed System-1 quality gate", "validation": answers},
        )
    return answers


async def analyze_scene_and_subjects(
    client: httpx.AsyncClient,
    bg_b64: str,
    subj_b64: str,
    target_style: str | None,
    people_count: int | None,
) -> dict:
    constraints = []
    if people_count is not None:
        constraints.append(f"Target people count: {people_count}.")
    if target_style:
        constraints.append(f"Target pose style/theme: {target_style}.")
    extra_clause = (" " + " ".join(constraints)) if constraints else ""

    payload = {
        "model": config.vlm_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "Analyze Image 1 (background scene) and Image 2 (subject reference). "
                            "Return ONLY valid JSON with keys:\n"
                            "- bg_desc (string describing the background setting, furniture layout, and lighting)\n"
                            "- bg_angle (string)\n"
                            "- available_supports (list chosen ONLY from: seated, ground, leaning, lying, airborne. "
                            "CRITICAL: Include 'seated' if a sofa, couch, chair, or bench is visible; "
                            "include 'ground' ONLY if clear, unobstructed floor space is visible for standing—do NOT list 'ground' if furniture such as a sofa occupies the foreground)\n"
                            "- available_props (list of visible furniture/objects such as: sofa, chair, table, stairs, wall, railing, bed)\n"
                            "- placement_hint (short phrase stating exact safe placement in Image 1, e.g., 'seated on the white sofa in the foreground' or 'standing on the open floor on the left')\n"
                            "- subject_count (int 1-4)\n"
                            "- subject_descs (list of lowercase appearance strings starting with 'a person...' describing clothing, hair, and face)\n"
                            "- pose_search_query (string combining the required posture from available_supports, background theme, and target pose style)."
                            + extra_clause
                        ),
                    },
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{bg_b64}"}},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{subj_b64}"}},
                ],
            }
        ],
        "response_format": {"type": "json_object"},
        "chat_template_kwargs": {"enable_thinking": False},
        "max_tokens": 512,
    }
    res = await client.post(f"{config.router_url}/v1/chat/completions", json=payload, timeout=300.0)
    _raise_with_detail(res, "vlm")
    content = res.json()["choices"][0]["message"]["content"]
    return _parse_vlm_json(content, forced_count=people_count)


def _build_anchored_rag_query(analysis: dict, target_style: str | None) -> str:
    parts = []
    if target_style:
        parts.append(f"Target pose style: {target_style}.")
    bg_desc = (analysis.get("bg_desc") or "").strip()
    if bg_desc:
        parts.append(f"Background theme: {bg_desc}.")
    search_q = (analysis.get("pose_search_query") or "").strip()
    if search_q:
        parts.append(search_q)
    return " ".join(parts).strip()


async def retrieve_ranked_poses(
    client: httpx.AsyncClient,
    analysis: dict,
    target_style: str | None,
    top_k: int | None = None,
) -> list[dict]:
    limit = top_k or config.default_top_k
    query_text = _build_anchored_rag_query(analysis, target_style)

    emb_res = await client.post(
        f"{config.router_url}/v1/embeddings",
        json={"model": config.embed_model, "input": [query_text]},
        timeout=60.0,
    )
    _raise_with_detail(emb_res, "embeddings")

    try:
        emb_payload = emb_res.json()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=f"[embeddings] Invalid JSON response: {exc}") from exc

    emb_data = emb_payload.get("data") if isinstance(emb_payload, dict) else None
    if (
        not isinstance(emb_data, list)
        or not emb_data
        or not isinstance(emb_data[0], dict)
        or not emb_data[0].get("embedding")
    ):
        raise HTTPException(
            status_code=502,
            detail=f"[embeddings] Missing or empty embedding vector in response: {str(emb_payload)[:300]}",
        )
    query_vec = Vector(emb_data[0]["embedding"])

    subj_count = analysis.get("subject_count", 1)
    raw_supports = [s.lower().strip() for s in (analysis.get("available_supports") or ["ground"])]
    mapped = [SUPPORT_ALIASES.get(s, s) for s in raw_supports]
    supports = [s for s in dict.fromkeys(mapped) if s in DB_SUPPORTS] or ["ground"]
    props = analysis.get("available_props") or []

    pool = await get_db_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT filename, image_path, raw_json
                FROM pose_templates
                WHERE valid = TRUE
                  AND count = %s
                  AND support = ANY(%s)
                  AND (prop IS NULL OR prop = ANY(%s))
                ORDER BY embedding <=> %s
                LIMIT %s;
                """,
                (subj_count, supports, props, query_vec, limit),
            )
            rows = await cur.fetchall()

            if not rows:
                await cur.execute(
                    """
                    SELECT filename, image_path, raw_json
                    FROM pose_templates
                    WHERE valid = TRUE AND count = %s AND prop IS NULL
                    ORDER BY embedding <=> %s
                    LIMIT %s;
                    """,
                    (subj_count, query_vec, limit),
                )
                rows = await cur.fetchall()

            if not rows:
                await cur.execute(
                    """
                    SELECT filename, image_path, raw_json
                    FROM pose_templates
                    WHERE valid = TRUE AND count = %s
                    ORDER BY embedding <=> %s
                    LIMIT %s;
                    """,
                    (subj_count, query_vec, limit),
                )
                rows = await cur.fetchall()

    if not rows:
        raise HTTPException(status_code=404, detail="No matching pose templates found in database.")

    candidates = [
        {
            "filename": r[0],
            "image_path": r[1],
            "metadata": r[2],
            "relevance_score": None,
        }
        for r in rows
    ]

    if len(candidates) == 1:
        return candidates

    docs = [
        f"{c['metadata'].get('shot')}, {c['metadata'].get('angle')}, "
        f"tags: {', '.join(c['metadata'].get('tags', [])[:6])}. "
        f"{c['metadata'].get('group_prompt') or ''} {' '.join(c['metadata'].get('poses', []))}"
        for c in candidates
    ]
    try:
        rerank_res = await client.post(
            f"{config.router_url}/v1/rerank",
            json={"model": config.rerank_model, "query": query_text, "documents": docs},
            timeout=60.0,
        )
        if rerank_res.is_success:
            scored = []
            for item in rerank_res.json().get("results", []):
                idx = item.get("index")
                if isinstance(idx, int) and 0 <= idx < len(candidates):
                    cand = dict(candidates[idx])
                    cand["relevance_score"] = item.get("relevance_score")
                    scored.append(cand)
            if scored:
                scored.sort(key=lambda x: x["relevance_score"] or 0.0, reverse=True)
                return scored
    except Exception as exc:
        print(f"[PosePlugin Warn] Reranker error ({exc}), keeping pgvector order.", flush=True)

    return candidates


async def run_stage1_candidates(
    bg_bytes: bytes,
    subj_bytes: bytes,
    people_count: int | None = None,
    target_style: str | None = None,
    top_k: int | None = None,
    include_pose_images: bool = True,
) -> Stage1CandidatesResponse:
    """Executes Steps 1, 2, and 3, returning ranked poses for user selection."""
    if not bg_bytes or not subj_bytes:
        raise HTTPException(status_code=422, detail="Both background and subject images are required.")
    if people_count is not None and not (1 <= people_count <= 4):
        raise HTTPException(status_code=422, detail="people_count must be between 1 and 4.")

    t_total = time.perf_counter()
    client = get_http_client()
    effective_style = (target_style or "").strip() or None

    t0 = time.perf_counter()
    vlm_bg_b64, vlm_subj_b64 = await asyncio.to_thread(
        _prepare_vlm_images, bg_bytes, subj_bytes
    )
    preprocess_sec = round(time.perf_counter() - t0, 3)

    validation = {"skipped": True, "message": "Done asynchronously during upload"}
    validation_sec = 0.0

    # Step 2: Scene & Subject VLM Analysis (qwen-3.5-9b-vision)
    t0 = time.perf_counter()
    analysis = await analyze_scene_and_subjects(
        client, vlm_bg_b64, vlm_subj_b64, effective_style, people_count
    )
    analysis_sec = round(time.perf_counter() - t0, 3)

    # Step 3: Pose Candidate Retrieval & Reranking
    t0 = time.perf_counter()
    ranked_poses = await retrieve_ranked_poses(client, analysis, effective_style, top_k=top_k)
    retrieval_sec = round(time.perf_counter() - t0, 3)

    if include_pose_images:
        thumbs = await asyncio.gather(
            *(asyncio.to_thread(_encode_pose_thumbnail_b64, p["image_path"]) for p in ranked_poses)
        )
    else:
        thumbs = [None] * len(ranked_poses)

    candidates_out = [
        PoseCandidateOut(
            filename=p["filename"],
            relevance_score=p["relevance_score"],
            metadata=p["metadata"],
            preview_b64=thumb,
        )
        for p, thumb in zip(ranked_poses, thumbs)
    ]

    return Stage1CandidatesResponse(
        validation=validation,
        analysis=analysis,
        candidate_poses=candidates_out,
        timings_sec={
            "preprocess": preprocess_sec,
            "validation": validation_sec,
            "analysis": analysis_sec,
            "retrieval": retrieval_sec,
            "total": round(time.perf_counter() - t_total, 3),
        },
    )


# ==============================================================================
# STAGE 2: Step 4 (User Picks Pose -> Clicks Preview -> Generate Composite)
# ==============================================================================


async def _fetch_pose_record(filename: str) -> tuple[str, dict[str, Any]]:
    pool = await get_db_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT image_path, raw_json FROM pose_templates WHERE filename = %s LIMIT 1;",
                (filename,),
            )
            row = await cur.fetchone()

    if not row:
        raise HTTPException(status_code=404, detail=f"Pose template '{filename}' not found.")
    return row[0], row[1]


async def run_stage2_preview(
    bg_bytes: bytes,
    subj_bytes: bytes,
    selected_pose_filename: str,
    analysis: dict[str, Any] | None = None,
    target_style: str | None = None,
    cfg_scale: float = 1.0,
    steps: int | None = 16,
    max_edge: int = 1024,
    rewarm_after: bool | None = None,
) -> Stage2PreviewResponse:
    """Executes Step 4 using the user-selected pose from Stage 1."""
    if not bg_bytes or not subj_bytes:
        raise HTTPException(status_code=422, detail="Both background and subject images are required.")
    if not (256 <= max_edge <= 2048):
        raise HTTPException(status_code=422, detail="max_edge must be between 256 and 2048.")

    t_total = time.perf_counter()
    client = get_http_client()
    effective_style = (target_style or "").strip() or None

    pose_image_path, pose_metadata = await _fetch_pose_record(selected_pose_filename)

    # Fallback if caller did not pass Stage 1's analysis JSON back
    analysis_sec = 0.0
    if analysis is None:
        t0 = time.perf_counter()
        vlm_bg_b64, vlm_subj_b64 = await asyncio.to_thread(_prepare_vlm_images, bg_bytes, subj_bytes)
        analysis = await analyze_scene_and_subjects(client, vlm_bg_b64, vlm_subj_b64, effective_style, None)
        analysis_sec = round(time.perf_counter() - t0, 3)

    fabricated_prompt = build_qwen_prompt(analysis, pose_metadata, target_style=effective_style)

    bg_jpg, subj_jpg, pose_jpg, target_size = await asyncio.to_thread(
        _prepare_stage2_images, bg_bytes, subj_bytes, pose_image_path, max_edge
    )

    sample_params: dict[str, Any] = {"cfg_scale": cfg_scale}
    if steps is not None:
        sample_params["sample_steps"] = steps

    full_prompt = f"{fabricated_prompt} {json.dumps({'sample_params': sample_params})}"

    files = [
        ("image[]", ("background.jpg", bg_jpg, "image/jpeg")),
        ("image[]", ("subject.jpg", subj_jpg, "image/jpeg")),
        ("image[]", ("pose.jpg", pose_jpg, "image/jpeg")),
    ]
    data = {
        "prompt": full_prompt,
        "n": "1",
        "size": target_size,
        "response_format": "b64_json",
    }

    t0 = time.perf_counter()
    res = await client.post(
        f"{config.router_url}/v1/images/edits",
        data=data,
        files=files,
        timeout=900.0,
    )
    _raise_with_detail(res, "images/edits")
    generation_sec = round(time.perf_counter() - t0, 3)
    output_b64 = res.json()["data"][0]["b64_json"]

    # Re-warm d1-omni-2b in background so Step 5 (capture similarity) is instant
    should_rewarm = config.rewarm_after_preview if rewarm_after is None else rewarm_after
    if should_rewarm:
        schedule_model_warmup(client)

    return Stage2PreviewResponse(
        selected_pose_filename=selected_pose_filename,
        fabricated_prompt=fabricated_prompt,
        timings_sec={
            "fallback_analysis": analysis_sec,
            "generation": generation_sec,
            "total": round(time.perf_counter() - t_total, 3),
        },
        image_b64=output_b64,
    )


# ==============================================================================
# STAGE 3: Post-Capture Similarity Check (d1-omni-2b Preview vs. Captured Photo)
# ==============================================================================


def _extract_expected_pct(answer_obj: dict[str, Any], max_score: float = 3.0) -> float:
    """Converts System-1 discrete score probabilities into a smooth 0-100 percentage."""
    probs = answer_obj.get("probabilities")
    if isinstance(probs, dict) and probs:
        expected = 0.0
        total_p = 0.0
        for k, p in probs.items():
            try:
                val = float(k)
                prob = float(p)
                expected += val * prob
                total_p += prob
            except (TypeError, ValueError):
                continue
        if total_p > 0:
            return round(max(0.0, min(100.0, ((expected / total_p) / max_score) * 100.0)), 1)

    raw_score = float(answer_obj.get("score", 0.0))
    return round(max(0.0, min(100.0, (raw_score / max_score) * 100.0)), 1)


async def evaluate_capture_similarity(
    preview_bytes: bytes,
    captured_bytes: bytes,
) -> CaptureSimilarityResponse:
    """Uses d1-omni-2b (/v1/systemone) to score similarity between preview and captured photo."""
    if not preview_bytes or not captured_bytes:
        raise HTTPException(status_code=422, detail="Both preview_image and captured_image are required.")

    t_total = time.perf_counter()
    client = get_http_client()
    warmup_wait_sec = await wait_for_model_warmup()

    t0 = time.perf_counter()
    prev_b64, cap_b64 = await asyncio.to_thread(
        _prepare_similarity_images, preview_bytes, captured_bytes, config.similarity_max_edge
    )
    preprocess_sec = round(time.perf_counter() - t0, 3)

    payload = {
        "model": config.sys1_model,
        "state": [
            {"type": "text", "text": "Image 1 (target AI preview composite):"},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{prev_b64}"}},
            {"type": "text", "text": "Image 2 (user captured photograph):"},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{cap_b64}"}},
        ],
        "questions": {
            "pose_alignment": {
                "type": "score",
                "instructions": "Rate how closely the person's body posture, head angle, and arm/leg positions in Image 2 match Image 1.",
                "criteria": [
                    "Completely different pose or posture",
                    "Roughly similar stance but major limb or head differences",
                    "Good pose match with minor arm, hand, or head angle differences",
                    "Near-identical body posture, limb positions, and head orientation",
                ],
            },
            "framing_and_angle": {
                "type": "score",
                "instructions": "Rate how closely the camera angle, shot distance, and subject placement in frame in Image 2 match Image 1.",
                "criteria": [
                    "Completely different framing, distance, or camera angle",
                    "Noticeably different crop or subject position",
                    "Similar framing and angle with minor offset",
                    "Matching camera angle, shot framing, and subject placement",
                ],
            },
            "scene_and_background": {
                "type": "score",
                "instructions": "Rate how closely the background environment, furniture interaction, and lighting in Image 2 match Image 1.",
                "criteria": [
                    "Different location or background setting",
                    "Same general area but noticeably different angle or lighting",
                    "Matching location and prop interaction with minor lighting shift",
                    "Virtually identical background, prop interaction, and lighting",
                ],
            },
            "overall_visual_match": {
                "type": "score",
                "instructions": "Rate the overall visual similarity between Image 2 (captured photo) and Image 1 (preview composite).",
                "criteria": [
                    "Very low overall similarity",
                    "Low to moderate similarity",
                    "Strong overall similarity with minor differences",
                    "Extremely high overall similarity",
                ],
            },
        },
    }

    t0 = time.perf_counter()
    res = await client.post(f"{config.router_url}/v1/systemone", json=payload, timeout=180.0)
    retried_at_smaller_size = False
    if _is_context_overflow(res) and config.similarity_retry_edge < config.similarity_max_edge:
        print(f"[PosePlugin] Similarity request exceeded model token capacity; retrying at {config.similarity_retry_edge}px", flush=True)
        prev_b64, cap_b64 = await asyncio.to_thread(
            _prepare_similarity_images, preview_bytes, captured_bytes, config.similarity_retry_edge
        )
        payload["state"][1]["image_url"]["url"] = f"data:image/jpeg;base64,{prev_b64}"
        payload["state"][3]["image_url"]["url"] = f"data:image/jpeg;base64,{cap_b64}"
        retried_at_smaller_size = True
        res = await client.post(f"{config.router_url}/v1/systemone", json=payload, timeout=180.0)
    _raise_with_detail(res, "systemone_similarity")
    inference_sec = round(time.perf_counter() - t0, 3)

    answers = res.json().get("answers", {})
    pose_pct = _extract_expected_pct(answers.get("pose_alignment", {}))
    framing_pct = _extract_expected_pct(answers.get("framing_and_angle", {}))
    scene_pct = _extract_expected_pct(answers.get("scene_and_background", {}))
    overall_pct = _extract_expected_pct(answers.get("overall_visual_match", {}))

    # Weighted composite similarity (pose 45%, framing 20%, scene 15%, overall 20%)
    weighted_score = round(
        (0.45 * pose_pct) + (0.20 * framing_pct) + (0.15 * scene_pct) + (0.20 * overall_pct),
        1,
    )

    return CaptureSimilarityResponse(
        similarity_score=weighted_score,
        passed=weighted_score >= config.similarity_pass_threshold,
        threshold=config.similarity_pass_threshold,
        breakdown=SimilarityBreakdown(
            pose_alignment=pose_pct,
            framing_and_angle=framing_pct,
            scene_and_background=scene_pct,
            overall_visual_match=overall_pct,
        ),
        raw_answers=answers,
        timings_sec={
            "preprocess": preprocess_sec,
            "preload_wait": warmup_wait_sec,
            "inference": inference_sec,
            "retried_at_smaller_size": int(retried_at_smaller_size),
            "image_edge_used": config.similarity_retry_edge if retried_at_smaller_size else config.similarity_max_edge,
            "total": round(time.perf_counter() - t_total, 3),
        },
    )


# ==============================================================================
# Pluggable FastAPI Router
# ==============================================================================

pose_router = APIRouter(tags=["Pose Guided Composite"])

@pose_router.post("/validate-upload", response_model=ImageValidationResponse)
async def validate_upload_endpoint(
    image: UploadFile = File(...),
    kind: str = Form(...),
    people_count: int | None = Form(None),
):
    """Real, fail-closed Stage-0 System-1 content validation for EACH image."""
    if kind not in ("background", "group"):
        raise HTTPException(status_code=422, detail="kind must be background or group")
    if kind == "group" and (people_count is None or not 1 <= people_count <= 4):
        raise HTTPException(status_code=422, detail="people_count must be 1..4 for group images")
    img_bytes = await image.read()
    if not img_bytes or len(img_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image must be 1 byte to 10 MB")

    await wait_for_model_warmup()
    client = get_http_client()
    img_b64 = await asyncio.to_thread(
        lambda: base64.b64encode(normalize_to_jpeg_bytes(img_bytes, quality=80, max_edge=224)).decode()
    )
    questions = {
        "valid": {"type": "choice", "instructions": "Is this a readable, clear, real photograph?",
                  "criteria": {"yes": "Readable photograph", "no": "Blank, corrupt, or unreadable"}},
        "usability": {"type": "score", "instructions": "Rate visibility, sharpness, and usable content.",
                      "criteria": ["Unusable", "Poor visibility", "Usable", "Very clear"]},
    }
    if kind == "background":
        questions["has_people"] = {
            "type": "choice", "instructions": "Is ANY person or human body visible anywhere in this background?",
            "criteria": {"yes": "One or more people visible", "no": "No people at all"},
        }
    else:
        questions["people_count_match"] = {
            "type": "choice",
            "instructions": f"Count the visible people carefully. Are there EXACTLY {people_count} people (not fewer or more)?",
            "criteria": {"yes": f"Exactly {people_count} people", "no": "Wrong number of people"},
        }
        questions["full_body_visible"] = {
            "type": "choice",
            "instructions": "For EVERY person, is the complete body visible from top of head to both feet, without cropping or occlusion?",
            "criteria": {"yes": "Every person fully visible head to feet", "no": "At least one person cropped or obscured"},
        }

    payload = {
        "model": config.sys1_model,
        "state": [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}}],
        "questions": questions,
    }
    res = await client.post(f"{config.router_url}/v1/systemone", json=payload, timeout=120.0)
    _raise_with_detail(res, "systemone_validate")
    answers = res.json().get("answers") or {}

    def yes(key: str) -> bool:
        return str((answers.get(key) or {}).get("choice", "")).lower() == "yes"

    try:
        score = float((answers.get("usability") or {}).get("score"))
    except (TypeError, ValueError):
        score = 0.0  # Missing/unknown results must never produce a false positive.
    issues: list[str] = []
    if not yes("valid"):
        issues.append("AI không thể xác nhận ảnh rõ nét và hợp lệ.")
    if score < 1.0:
        issues.append("Ảnh quá mờ, tối hoặc khó sử dụng.")
    if kind == "background":
        if not ((answers.get("has_people") or {}).get("choice") == "no"):
            issues.append("Ảnh nền có người hoặc AI không thể xác nhận nền trống.")
    else:
        if not yes("people_count_match"):
            issues.append(f"Ảnh cần có đúng {people_count} người.")
        if not yes("full_body_visible"):
            issues.append("Cần nhìn rõ toàn thân tất cả mọi người từ đầu đến chân.")
    return ImageValidationResponse(valid=not issues, usability_score=score, issues=issues)


@pose_router.post("/pose-candidates", response_model=Stage1CandidatesResponse)
async def stage1_pose_candidates_endpoint(
    background: UploadFile = File(...),
    subject: UploadFile = File(...),
    people_count: int | None = Form(None),
    target_style: str | None = Form(None),
    top_k: int | None = Form(None),
    include_pose_images: bool = Form(True),
):
    """Stage 1 (Steps 1-3): Validate inputs, analyze scene/subject, return ranked pose options."""
    bg_bytes = await background.read()
    subj_bytes = await subject.read()
    return await run_stage1_candidates(
        bg_bytes=bg_bytes,
        subj_bytes=subj_bytes,
        people_count=people_count,
        target_style=target_style,
        top_k=top_k,
        include_pose_images=include_pose_images,
    )


@pose_router.post("/preview", response_model=Stage2PreviewResponse)
async def stage2_preview_endpoint(
    background: UploadFile = File(...),
    subject: UploadFile = File(...),
    selected_pose_filename: str = Form(...),
    analysis_json: str | None = Form(None),
    target_style: str | None = Form(None),
    cfg_scale: float = Form(1.0),
    steps: int | None = Form(16),
    max_edge: int = Form(1024),
):
    """Stage 2 (Step 4): Generate composite preview after user selects a pose."""
    bg_bytes = await background.read()
    subj_bytes = await subject.read()

    parsed_analysis = None
    if analysis_json:
        try:
            parsed_analysis = json.loads(analysis_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid analysis_json: {exc}") from exc

    return await run_stage2_preview(
        bg_bytes=bg_bytes,
        subj_bytes=subj_bytes,
        selected_pose_filename=selected_pose_filename,
        analysis=parsed_analysis,
        target_style=target_style,
        cfg_scale=cfg_scale,
        steps=steps,
        max_edge=max_edge,
    )


@pose_router.post("/similarity", response_model=CaptureSimilarityResponse)
async def stage3_similarity_endpoint(
    preview_image: UploadFile = File(...),
    captured_image: UploadFile = File(...),
):
    """Stage 3: Score similarity (0-100%) between the generated preview and user's captured photo."""
    preview_bytes = await preview_image.read()
    captured_bytes = await captured_image.read()
    return await evaluate_capture_similarity(
        preview_bytes=preview_bytes,
        captured_bytes=captured_bytes,
    )




@pose_router.get("/health")
async def ai_health_endpoint():
    """Health check endpoint for Node.js proxy and frontend diagnostics."""
    return {
        "status": "ok",
        "service": "poseximi-ai-pipeline",
        "router_url": config.router_url,
        "models": {
            "sys1": config.sys1_model,
            "vlm": config.vlm_model,
            "embed": config.embed_model,
            "rerank": config.rerank_model,
        },
        "similarity_pass_threshold": config.similarity_pass_threshold,
        "model_warmup": dict(_model_warmup_state),
        "similarity_max_edge": config.similarity_max_edge,
        "similarity_retry_edge": config.similarity_retry_edge,
    }

# Standalone app fallback if run independently via `uvicorn pose_pipeline_plugin:app`
@asynccontextmanager
async def _standalone_lifespan(app: FastAPI):
    await startup_warmup(warm_vlm=True)
    try:
        yield
    finally:
        await shutdown_cleanup()


app = FastAPI(title="Pose-Guided Composite Service", lifespan=_standalone_lifespan)
app.include_router(pose_router, prefix="/api/v1")

if __name__ == "__main__":
    import uvicorn

    ai_host = os.getenv("AI_HOST", "127.0.0.1")
    ai_port = int(os.getenv("AI_PORT", "8001"))
    uvicorn.run("backend.ai.pose_pipeline_plugin:app", host=ai_host, port=ai_port, reload=False)
