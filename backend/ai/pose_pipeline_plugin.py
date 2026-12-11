import asyncio
import base64
import io
import json
import os
import random
import re
import time
import uuid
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

from backend.ai.yolo_pose_service import (
    BONE_GROUPS,
    compute_yolo_pose_score,
    evaluate_group_angle_deltas,
    extract_skeleton_from_bytes,
    map_group_status_to_bones,
    match_live_to_reference_persons,
    summarize_skeleton_comparison,
    visible_bone_groups,
    visible_bone_groups_for_person,
)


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
    sys1_model: str = os.getenv("SYS1_MODEL", "d1-2b")
    vlm_model: str = os.getenv("VLM_MODEL", "qwen-3.5-9b-vision")
    embed_model: str = os.getenv("EMBED_MODEL", "bge-m3")
    rerank_model: str = os.getenv("RERANK_MODEL", "bge-reranker-v2-m3")
    router_admin_token: str | None = os.getenv("ROUTER_ADMIN_TOKEN") or None
    default_top_k: int = max(1, min(24, int(os.getenv("POSE_TOP_K", "6"))))
    enable_live_benchmarks: bool = os.getenv("ENABLE_LIVE_BENCHMARKS", "true").strip().lower() not in ("0", "false", "no")
    upload_usability_min_score: float = float(os.getenv("UPLOAD_USABILITY_MIN_SCORE", "1.5"))
    upload_validate_max_edge: int = max(256, min(768, int(os.getenv("UPLOAD_VALIDATE_MAX_EDGE", "512"))))
    sys1_choice_min_prob: float = float(os.getenv("SYS1_CHOICE_MIN_PROB", "0.60"))
    rag_max_cosine_distance: float = float(os.getenv("RAG_MAX_COSINE_DISTANCE", "0.65"))
    rerank_min_score: float = float(os.getenv("RERANK_MIN_SCORE", "0.15"))
    similarity_pass_threshold: float = float(os.getenv("SIMILARITY_PASS_THRESHOLD", "70.0"))
    similarity_pose_min_threshold: float = float(os.getenv("SIMILARITY_POSE_MIN_THRESHOLD", "70.0"))
    similarity_person_min_prob: float = float(os.getenv("SIMILARITY_PERSON_MIN_PROB", "0.65"))
    similarity_count_min_prob: float = float(os.getenv("SIMILARITY_COUNT_MIN_PROB", "0.50"))
    # System-1 image-token count depends on its tokenizer; retry smaller if the context overflows.
    similarity_max_edge: int = max(96, min(512, int(os.getenv("SIMILARITY_MODEL_MAX_EDGE", "512"))))
    similarity_retry_edge: int = max(128, min(384, int(os.getenv("SIMILARITY_RETRY_MAX_EDGE", "256"))))
    yolo_pose_model: str = os.getenv("YOLO_POSE_MODEL", "yolo11n-pose.pt")
    yolo_pose_device: str = os.getenv("YOLO_POSE_DEVICE", "cpu")
    skeleton_validate_model: str = os.getenv("SKELETON_VALIDATE_MODEL") or os.getenv("SYS1_MODEL", "d1-2b")
    skeleton_choice_min_prob: float = float(os.getenv("SKELETON_CHOICE_MIN_PROB", "0.45"))
    skeleton_angle_tolerance_deg: float = float(os.getenv("SKELETON_ANGLE_TOLERANCE_DEG", "15.0"))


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
_model_readiness_locks: dict[str, asyncio.Lock] = {}
_model_readiness_state: dict[str, str] = {}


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
    yolo_pose: float | None = None
    sys1_pose: float | None = None
    pose_details: float | None = None
    framing_and_angle: float = 0.0
    scene_and_background: float = 0.0
    overall_visual_match: float = 0.0


class CaptureSimilarityResponse(BaseModel):
    similarity_score: float  # 0.0 - 100.0
    passed: bool
    threshold: float
    breakdown: SimilarityBreakdown
    has_person: bool = True
    subject_count_match: bool = True
    gate_reason: str | None = None
    reference_mode: str = "composite"
    coaching_title: str | None = None
    coaching_tips: list[str] = []
    raw_answers: dict[str, Any]
    timings_sec: dict[str, float]


class PoseSkeletonResponse(BaseModel):
    image_width: int
    image_height: int
    person_count: int
    persons: list[dict[str, Any]]
    bones: list[dict[str, Any]]
    timings_sec: dict[str, float]


class SkeletonValidateResponse(BaseModel):
    person_detected: bool
    expected_people: int | None = None
    detected_people: int = 0
    group_status: dict[str, bool]
    bone_status: dict[str, bool]
    person_bone_status: list[dict[str, bool]] = []
    live_person_bone_status: list[dict[str, bool]] = []
    all_correct: bool
    raw_answers: dict[str, Any]
    timings_sec: dict[str, float]


# ==============================================================================
# Shared Client, DB Pool & VRAM Lifecycle Helpers
# ==============================================================================


def get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(900.0, connect=10.0),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
        )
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
        try:
            payload = res.json()
        except ValueError:
            payload = res.text
        upstream_detail = payload.get("detail", payload) if isinstance(payload, dict) else payload
        print(f"[PosePlugin] [{step}] Router {res.status_code}: {str(upstream_detail)[:1000]}", flush=True)
        retry_after = res.headers.get("retry-after")
        headers = {"Retry-After": retry_after} if retry_after else None
        is_busy = res.status_code == 503
        raise HTTPException(
            status_code=res.status_code,
            detail={
                "message": "AI service is busy" if is_busy else "AI processing failed",
                "code": "AI_BUSY" if is_busy else "AI_ROUTER_ERROR",
            },
            headers=headers,
        )


async def preload_llama_model(client: httpx.AsyncClient, model_name: str) -> bool:
    t0 = time.perf_counter()
    headers = {}
    if config.router_admin_token:
        headers["X-Router-Admin-Token"] = config.router_admin_token
    try:
        res = await client.post(
            f"{config.router_url}/v1/models/load",
            json={"model": model_name},
            headers=headers,
            timeout=180.0,
        )
        _raise_with_detail(res, f"model_load:{model_name}")
        elapsed = round(time.perf_counter() - t0, 2)
        print(f"[PosePlugin] Loaded {model_name} ({elapsed}s)", flush=True)
        return True
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[PosePlugin] Unable to load model {model_name}: {exc}", flush=True)
        raise HTTPException(
            status_code=502,
            detail={"message": "AI service is temporarily unavailable", "code": "AI_BACKEND_UNAVAILABLE"},
        ) from exc


async def ensure_model_ready(client: httpx.AsyncClient, model_name: str) -> float:
    """Checks active router residency and coalesces loads for the requested model."""
    lock = _model_readiness_locks.setdefault(model_name, asyncio.Lock())
    start = time.perf_counter()
    async with lock:
        _model_readiness_state[model_name] = "checking"
        try:
            response = await client.get(f"{config.router_url}/models", timeout=10.0)
            _raise_with_detail(response, "models")
            try:
                model_payload = response.json()
            except ValueError as exc:
                print(f"[PosePlugin] Router returned invalid model-list JSON: {exc}", flush=True)
                raise HTTPException(
                    status_code=502,
                    detail={"message": "AI service returned an unexpected response", "code": "AI_ROUTER_ERROR"},
                ) from exc
            models = model_payload.get("data", []) if isinstance(model_payload, dict) else []
            if not isinstance(models, list):
                print("[PosePlugin] Router returned an invalid model list", flush=True)
                raise HTTPException(
                    status_code=502,
                    detail={"message": "AI service returned an unexpected response", "code": "AI_ROUTER_ERROR"},
                )
            if any(item.get("id") == model_name for item in models if isinstance(item, dict)):
                _model_readiness_state[model_name] = "ready"
                return round(time.perf_counter() - start, 3)
            await preload_llama_model(client, model_name)
            _model_readiness_state[model_name] = "ready"
            return round(time.perf_counter() - start, 3)
        except Exception:
            _model_readiness_state[model_name] = "failed"
            raise


async def startup_resources() -> None:
    """Initialize shared resources without switching GPU groups at startup."""
    get_http_client()
    pool = await get_db_pool()
    try:
        await ensure_benchmark_table(pool)
    except Exception as exc:
        print(f"[PosePlugin Warn] Benchmark table init deferred ({exc})", flush=True)


async def shutdown_cleanup() -> None:
    """Call from your existing FastAPI shutdown/lifespan hook."""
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
        print(f"[PosePlugin] Invalid or corrupted image file: {exc}", flush=True)
        raise HTTPException(status_code=422, detail="Invalid or corrupted image file.") from exc


def compute_target_size(img_bytes: bytes, max_edge: int = 1024) -> str:
    with Image.open(io.BytesIO(img_bytes)) as img:
        w, h = img.size
    scale = max_edge / max(w, h)
    new_w = max(64, round((w * scale) / 64) * 64)
    new_h = max(64, round((h * scale) / 64) * 64)
    return f"{new_w}x{new_h}"


def _prepare_stage1_images(bg_bytes: bytes, subj_bytes: bytes) -> tuple[str, str, str, str]:
    sys1_bg = base64.b64encode(normalize_to_jpeg_bytes(bg_bytes, quality=85, max_edge=384)).decode()
    sys1_subj = base64.b64encode(normalize_to_jpeg_bytes(subj_bytes, quality=85, max_edge=384)).decode()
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
        print(f"[PosePlugin] Pose template image unreadable on disk: {exc}", flush=True)
        raise HTTPException(status_code=500, detail="Pose template image unavailable.") from exc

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
    prev_b64 = base64.b64encode(normalize_to_jpeg_bytes(preview_bytes, quality=85, max_edge=edge)).decode()
    cap_b64 = base64.b64encode(normalize_to_jpeg_bytes(captured_bytes, quality=85, max_edge=edge)).decode()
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


def _strip_pose_location_bias(pose_text: str, preserve_group_positions: bool = False) -> str:
    pattern = (
        r"\bseated at a table\b,?\s*"
        if preserve_group_positions
        else r"\b(?:on the (?:left|right)|centered in frame|in the (?:foreground|background|center)|seated at a table)\b,?\s*"
    )
    cleaned = re.sub(pattern, "", pose_text, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", cleaned).strip(" ,.")


def build_qwen_prompt(analysis: dict, pose_json: dict, target_style: str | None = None) -> str:
    subject_descs = analysis.get("subject_descs") or ["the person from Picture 2"]
    pose_text_raw = " ".join(
        filter(None, [pose_json.get("group_prompt") or "", *(pose_json.get("poses") or [])])
    )

    hands_occupied = bool(
        re.search(
            r"\b(?:hands?\s+(?:in|inside)\s+pockets?|arms?\s+crossed|hands?\s+(?:clasped|behind\s+back|on\s+hips?)|clasped\s+hands|holding\s+hands)\b",
            pose_text_raw,
            re.I,
        )
    )
    cleaned_subjects = [
        re.sub(r",?\s*\b(?:holding|carrying)\b[^,;.]*", "", desc, flags=re.I).strip(" ,")
        if hands_occupied
        else desc
        for desc in subject_descs
    ]

    subject_count = len(cleaned_subjects)
    is_group = subject_count > 1
    subject_refs = (
        [f"Subject {i + 1}" for i in range(subject_count)]
        if is_group
        else ["the subject"]
    )
    subjects_block = (
        "; ".join(f"Subject {i + 1}: {desc}" for i, desc in enumerate(cleaned_subjects))
        if is_group
        else cleaned_subjects[0]
    )

    bound_poses = [
        _strip_pose_location_bias(
            _bind_subject_tokens(p, subject_refs),
            preserve_group_positions=is_group,
        )
        for p in pose_json.get("poses", [])
    ]
    bound_group = _strip_pose_location_bias(
        _bind_subject_tokens(pose_json.get("group_prompt") or "", subject_refs),
        preserve_group_positions=is_group,
    )

    pose_block = " ".join(filter(None, [bound_group, *bound_poses])).strip()

    shot_label = str(pose_json.get("shot", "full body")).replace("_", " ")
    angle_label = str(pose_json.get("angle", "eye level")).replace("_", " ")
    style_clause = f" Overall mood and pose style: {target_style}." if target_style else ""

    pose_support = (pose_json.get("support") or "ground").lower()
    placement_hint = (analysis.get("placement_hint") or "").strip().rstrip(".")

    posture_verbs = {
        "seated": ("seat", "seated", "sitting", "sit"),
        "lying": ("lying", "lie", "reclining", "recline"),
        "leaning": ("lean", "leaning"),
        "ground": ("stand", "standing", "walk", "walking"),
        "airborne": ("jump", "jumping", "airborne", "leap", "leaping", "mid-air", "floating"),
    }
    hint_lower = placement_hint.lower()
    conflicting_keywords = [
        kw
        for sup, kws in posture_verbs.items()
        if sup != pose_support
        for kw in kws
    ]
    has_conflict = any(re.search(rf"\b{re.escape(kw)}\b", hint_lower) for kw in conflicting_keywords)
    hint_suffix = f" ({placement_hint})" if (placement_hint and not has_conflict) else ""

    subject_ref = "the subject" if subject_count == 1 else f"all {subject_count} subjects"
    count_clause = (
        f" Include all {subject_count} subjects clearly without omitting, merging, or duplicating anyone; "
        f"render strictly {subject_count} people total with no extra people."
        if is_group
        else " Render strictly 1 person total in the image; do not duplicate the subject or add any extra people."
    )

    if pose_support == "seated":
        placement_clause = (
            f"Seat {subject_ref} naturally on the existing seating in Picture 1{hint_suffix} "
            f"with realistic cushion compression and contact shadows."
        )
    elif pose_support == "lying":
        placement_clause = (
            f"Position {subject_ref} lying naturally on the existing surface in Picture 1{hint_suffix} "
            f"with realistic contact shadows."
        )
    elif pose_support == "leaning":
        placement_clause = (
            f"Position {subject_ref} leaning naturally against an existing surface in Picture 1{hint_suffix} "
            f"with realistic contact shadows."
        )
    elif pose_support == "airborne":
        placement_clause = (
            f"Position {subject_ref} mid-air in a natural jumping/airborne posture above the open floor in Picture 1{hint_suffix} "
            f"with realistic cast shadows on the ground below."
        )
    else:
        placement_clause = (
            f"Place {subject_ref} naturally on the open floor in Picture 1{hint_suffix} "
            f"in the exact posture from Picture 3 without altering furniture."
        )

    return (
        f"Composite {subjects_block} from Picture 2 into Picture 1 "
        f"({analysis.get('bg_desc', 'natural environment')}). "
        f"Strictly preserve Picture 1's exact background, furniture, sofas, tables, architecture, and sharpness "
        f"without removing, altering, flattening, or blurring anything in Picture 1. "
        f"Transfer ONLY the body posture and limb positions from Picture 3 "
        f"(framing: {shot_label}, camera angle: {angle_label}; {pose_block}), "
        f"ignoring Picture 3's clothing, hair, shoes, props, and background.{style_clause} "
        f"Strictly preserve Picture 2's exact identity, face, hair, outfit, footwear, and headwear.{count_clause} "
        f"{placement_clause} Match lighting, shadows, scale, and perspective."
    )


# ==============================================================================
# STAGE 1: Steps 1, 2, 3 (Validate -> Analyze -> Retrieve Pose Candidates)
# ==============================================================================


def _parse_vlm_json(content: str, forced_count: int | None = None) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        print(f"[PosePlugin] [vlm] Non-JSON response: {content[:400]}", flush=True)
        raise HTTPException(status_code=502, detail="AI analysis returned an unexpected format.")

    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        print(f"[PosePlugin] [vlm] JSON decode error ({exc}): {match.group(0)[:400]}", flush=True)
        raise HTTPException(
            status_code=502,
            detail="AI analysis returned an unexpected format.",
        ) from exc

    if not isinstance(data, dict):
        print("[PosePlugin] [vlm] Expected JSON object from VLM.", flush=True)
        raise HTTPException(status_code=502, detail="AI analysis returned an unexpected format.")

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
    await ensure_model_ready(client, config.sys1_model)
    payload = {
        "model": config.sys1_model,
        "state": {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Image 1 (background scene):"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{bg_b64}"}},
                        {"type": "text", "text": "Image 2 (subject reference):"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{subj_b64}"}},
                    ],
                }
            ]
        },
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
        not _choice_matches(answers.get("bg_valid"), "yes", config.sys1_choice_min_prob)
        or not _choice_matches(answers.get("subj_valid"), "yes", config.sys1_choice_min_prob)
        or _extract_expected_score(answers.get("bg_usability"), default=0.0) < config.upload_usability_min_score
        or _extract_expected_score(answers.get("subject_usability"), default=0.0) < config.upload_usability_min_score
    ):
        raise HTTPException(
            status_code=422,
            detail={"message": "Input images did not pass quality check.", "validation": answers},
        )
    return answers


async def analyze_scene_and_subjects(
    client: httpx.AsyncClient,
    bg_b64: str,
    subj_b64: str,
    target_style: str | None,
    people_count: int | None,
) -> dict:
    await ensure_model_ready(client, config.vlm_model)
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
                            "include 'ground' whenever clear floor or ground space is visible for standing (even if furniture such as a sofa is also in the room)—omit 'ground' ONLY if furniture fills the entire standing area)\n"
                            "- available_props (list of visible furniture/objects such as: sofa, chair, table, stairs, wall, railing, bed)\n"
                            "- placement_hint (short phrase stating exact safe placement in Image 1, e.g., 'seated on the white sofa in the foreground' or 'standing on the open floor on the left')\n"
                            "- subject_count (int 1-4)\n"
                            "- subject_descs (list of lowercase appearance strings starting with 'a person...' describing clothing, hair, and face)\n"
                            "- pose_search_query (string combining the required posture from available_supports, background theme, and target pose style)."
                            + extra_clause
                        ),
                    },
                    {
                        "type": "text",
                        "text": "Image 1 (background scene ONLY — describe bg_desc, bg_angle, available_supports, available_props, and placement_hint from this image):",
                    },
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{bg_b64}"}},
                    {
                        "type": "text",
                        "text": "Image 2 (subject reference ONLY — determine subject_count and subject_descs from this image):",
                    },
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
    limit = max(1, min(24, int(top_k or config.default_top_k)))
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
        print(f"[PosePlugin] [embeddings] Invalid JSON response: {exc}", flush=True)
        raise HTTPException(status_code=502, detail="AI search returned an unexpected response.") from exc

    emb_data = emb_payload.get("data") if isinstance(emb_payload, dict) else None
    if (
        not isinstance(emb_data, list)
        or not emb_data
        or not isinstance(emb_data[0], dict)
        or not emb_data[0].get("embedding")
    ):
        print(f"[PosePlugin] [embeddings] Missing or empty embedding vector in response: {str(emb_payload)[:300]}", flush=True)
        raise HTTPException(
            status_code=502,
            detail="AI search returned an unexpected response.",
        )
    query_vec = Vector(emb_data[0]["embedding"])

    subj_count = analysis.get("subject_count", 1)
    raw_supports = [s.lower().strip() for s in (analysis.get("available_supports") or ["ground"])]
    mapped = [SUPPORT_ALIASES.get(s, s) for s in raw_supports]
    supports = [s for s in dict.fromkeys(mapped) if s in DB_SUPPORTS] or ["ground"]
    props = analysis.get("available_props") or []

    rows: list[tuple[Any, ...]] = []
    seen_filenames: list[str] = []

    async def _collect(cur: Any, sql_where: str, params: tuple[Any, ...]) -> None:
        remaining = limit - len(rows)
        if remaining <= 0:
            return
        exclude_clause = ""
        full_params: tuple[Any, ...] = (query_vec, *params)
        if seen_filenames:
            exclude_clause = " AND NOT (filename = ANY(%s))"
            full_params = (*full_params, seen_filenames)
        full_params = (*full_params, query_vec, remaining)
        await cur.execute(
            f"""
            SELECT filename, image_path, raw_json, (embedding <=> %s) AS distance
            FROM pose_templates
            WHERE valid = TRUE AND {sql_where}{exclude_clause}
            ORDER BY embedding <=> %s
            LIMIT %s;
            """,
            full_params,
        )
        for row in await cur.fetchall():
            if row[0] not in seen_filenames:
                rows.append(row)
                seen_filenames.append(row[0])

    pool = await get_db_pool()
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await _collect(
                cur,
                "count = %s AND support = ANY(%s) AND (prop IS NULL OR prop = ANY(%s))",
                (subj_count, supports, props),
            )
            await _collect(
                cur,
                "count = %s AND support = ANY(%s) AND prop IS NULL",
                (subj_count, supports),
            )
            await _collect(cur, "count = %s AND prop IS NULL", (subj_count,))
            await _collect(cur, "count = %s", (subj_count,))

    if not rows:
        raise HTTPException(status_code=404, detail="No matching pose templates found in database.")

    within_dist = [
        r for r in rows
        if r[3] is None or float(r[3]) <= config.rag_max_cosine_distance
    ]
    outside_dist = [
        r for r in rows
        if r[3] is not None and float(r[3]) > config.rag_max_cosine_distance
    ]
    rows = (within_dist + outside_dist)[:limit]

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
        f"support: {c['metadata'].get('support', 'ground')}, "
        f"prop: {c['metadata'].get('prop') or 'none'}, "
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
                above_min = [
                    c for c in scored
                    if c["relevance_score"] is None or float(c["relevance_score"]) >= config.rerank_min_score
                ]
                below_min = [
                    c for c in scored
                    if c["relevance_score"] is not None and float(c["relevance_score"]) < config.rerank_min_score
                ]
                return (above_min + below_min)[:limit]
    except Exception as exc:
        print(f"[PosePlugin Warn] Reranker error ({exc}), keeping pgvector order.", flush=True)

    return candidates[:limit]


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


async def _count_preview_people(image_b64: str) -> int | None:
    try:
        img_bytes = base64.b64decode(image_b64)
        result = await asyncio.to_thread(
            extract_skeleton_from_bytes,
            img_bytes,
            model_name=config.yolo_pose_model,
            device=config.yolo_pose_device,
            max_people=4,
        )
        return int(result.get("raw_person_count", result.get("person_count", 0)))
    except Exception as exc:
        print(f"[PosePlugin Warn] Stage 2 person-count check skipped ({exc}).", flush=True)
        return None


def _expected_subject_count(analysis: dict[str, Any] | None) -> int:
    if not isinstance(analysis, dict):
        return 0
    raw = analysis.get("subject_count")
    try:
        if raw is not None:
            return max(0, int(raw))
    except (TypeError, ValueError):
        pass
    descs = analysis.get("subject_descs")
    return len(descs) if isinstance(descs, list) else 0


async def _request_stage2_edit(
    client: httpx.AsyncClient,
    fabricated_prompt: str,
    sample_params: dict[str, Any],
    bg_jpg: bytes,
    subj_jpg: bytes,
    pose_jpg: bytes,
    target_size: str,
) -> str:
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
    res = await client.post(
        f"{config.router_url}/v1/images/edits",
        data=data,
        files=files,
        timeout=900.0,
    )
    _raise_with_detail(res, "images/edits")
    return res.json()["data"][0]["b64_json"]


async def run_stage2_preview(
    bg_bytes: bytes,
    subj_bytes: bytes,
    selected_pose_filename: str,
    analysis: dict[str, Any] | None = None,
    target_style: str | None = None,
    cfg_scale: float = 1.0,
    steps: int | None = 16,
    max_edge: int = 1024,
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
    expected_count = _expected_subject_count(analysis)

    bg_jpg, subj_jpg, pose_jpg, target_size = await asyncio.to_thread(
        _prepare_stage2_images, bg_bytes, subj_bytes, pose_image_path, max_edge
    )

    sample_params: dict[str, Any] = {"cfg_scale": cfg_scale}
    if steps is not None:
        sample_params["sample_steps"] = steps

    t0 = time.perf_counter()
    output_b64 = await _request_stage2_edit(
        client, fabricated_prompt, sample_params, bg_jpg, subj_jpg, pose_jpg, target_size
    )

    t_check = time.perf_counter()
    if expected_count >= 1:
        count_1 = await _count_preview_people(output_b64)
        if count_1 is not None and count_1 != expected_count:
            print(
                f"[PosePlugin] Stage 2 person count mismatch for {selected_pose_filename}: "
                f"expected={expected_count}, got={count_1}; retrying once.",
                flush=True,
            )
            retry_params = {**sample_params, "seed": random.randint(1, 2**31 - 1)}
            retry_b64 = await _request_stage2_edit(
                client, fabricated_prompt, retry_params, bg_jpg, subj_jpg, pose_jpg, target_size
            )
            count_2 = await _count_preview_people(retry_b64)
            if count_2 is not None:
                diff_1 = abs(count_1 - expected_count)
                diff_2 = abs(count_2 - expected_count)
                if diff_2 < diff_1:
                    output_b64 = retry_b64
                print(
                    f"[PosePlugin] Stage 2 retry count for {selected_pose_filename}: "
                    f"attempt1={count_1} (diff={diff_1}), attempt2={count_2} (diff={diff_2}); "
                    f"picked={'attempt2' if diff_2 < diff_1 else 'attempt1'}.",
                    flush=True,
                )
    person_check_sec = round(time.perf_counter() - t_check, 3)
    generation_sec = round(time.perf_counter() - t0, 3)

    return Stage2PreviewResponse(
        selected_pose_filename=selected_pose_filename,
        fabricated_prompt=fabricated_prompt,
        timings_sec={
            "fallback_analysis": analysis_sec,
            "generation": generation_sec,
            "person_check": person_check_sec,
            "total": round(time.perf_counter() - t_total, 3),
        },
        image_b64=output_b64,
    )


# ==============================================================================
# STAGE 3: Post-Capture Similarity Check (d1-2b Preview vs. Captured Photo)
# ==============================================================================


def _extract_expected_score(answer_obj: dict[str, Any] | None, default: float = 0.0) -> float:
    """Computes expected score from System-1 probabilities or falls back to discrete score."""
    if not isinstance(answer_obj, dict) or not answer_obj:
        return default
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
            return expected / total_p

    try:
        return float(answer_obj["score"])
    except (KeyError, TypeError, ValueError):
        return default


def _extract_expected_pct(answer_obj: dict[str, Any] | None, max_score: float = 3.0) -> float:
    """Converts System-1 discrete score probabilities into a smooth 0-100 percentage."""
    expected = _extract_expected_score(answer_obj, default=0.0)
    return round(max(0.0, min(100.0, (expected / max_score) * 100.0)), 1)


def _choice_matches(
    answer_obj: dict[str, Any] | None,
    expected: str = "yes",
    min_prob: float = 0.60,
) -> bool:
    """Fail-closed choice check requiring exact label match and optional probability confidence."""
    if not isinstance(answer_obj, dict) or not answer_obj:
        return False
    choice = str(answer_obj.get("choice", "")).strip().lower()
    if choice != expected.lower():
        return False
    probs = answer_obj.get("probabilities")
    if isinstance(probs, dict) and probs:
        normalized = {str(k).strip().lower(): p for k, p in probs.items()}
        if expected.lower() in normalized:
            try:
                return float(normalized[expected.lower()]) >= min_prob
            except (TypeError, ValueError):
                return False
    return True


def _parse_coaching_json(content: str) -> tuple[str | None, list[str]]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (content or "").strip(), flags=re.IGNORECASE)
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        return None, []
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None, []
    if not isinstance(data, dict):
        return None, []
    raw_title = data.get("title")
    title = str(raw_title).strip() if isinstance(raw_title, str) and raw_title.strip() else None
    raw_tips = data.get("tips")
    tips: list[str] = []
    if isinstance(raw_tips, list):
        for item in raw_tips:
            text = str(item).strip() if item is not None else ""
            if text:
                tips.append(text)
    return title, tips[:5]


async def generate_similarity_coaching_vlm(
    client: httpx.AsyncClient,
    preview_bytes: bytes,
    captured_bytes: bytes,
    *,
    score_pct: float,
    passed: bool,
    pose_pct: float,
    pose_details_pct: float | None = None,
    yolo_pose_pct: float | None = None,
    sys1_pose_pct: float | None = None,
    framing_pct: float = 0.0,
    has_person: bool,
    subject_count_match: bool,
    expected_people: int | None,
    mode: str,
) -> tuple[str | None, list[str]]:
    """Uses VLM_MODEL from env to generate specific Vietnamese pose adjustment tips."""
    await ensure_model_ready(client, config.vlm_model)
    vlm_prev_b64, vlm_cap_b64 = await asyncio.to_thread(
        _prepare_vlm_images, preview_bytes, captured_bytes
    )
    img1_desc = (
        "Image 1 (target pose template)"
        if mode == "pose_template"
        else "Image 1 (reference AI preview showing the target pose)"
    )
    people_note = f"Expected people count: {expected_people}. " if expected_people is not None else ""
    yolo_note = f"yolo_pose={yolo_pose_pct}%, " if yolo_pose_pct is not None else "yolo_pose=unavailable, "
    sys1_note = (
        f"sys1_pose={sys1_pose_pct}% (major_pose={pose_pct}%, pose_details={pose_details_pct}%), "
        if sys1_pose_pct is not None
        else f"major_pose={pose_pct}%, "
    )
    status_note = (
        f"Measured Hybrid Pose score: {score_pct}% (passed={passed}, {yolo_note}{sys1_note}"
        f"has_person={has_person}, subject_count_match={subject_count_match}). {people_note}"
    )
    prompt = (
        "Bạn là huấn luyện viên tạo dáng chụp ảnh chuyên nghiệp. "
        "Hãy quan sát kỹ Image 1 (tư thế mẫu) và Image 2 (ảnh người dùng vừa chụp) để chấm nhận xét THUẦN VỀ TẠO DÁNG bằng tiếng Việt tự nhiên, cụ thể theo đúng những gì nhìn thấy trong hai ảnh (bỏ qua bối cảnh, ánh sáng hay trang phục).\n"
        f"Thông tin chấm điểm tham khảo: {status_note}\n"
        "Trả về DUY NHẤT JSON hợp lệ với 2 khóa:\n"
        '- "title": chuỗi tiêu đề ngắn bằng tiếng Việt cho mục Gợi ý điều chỉnh.\n'
        '- "tips": mảng gồm 2 đến 4 câu hướng dẫn cụ thể bằng tiếng Việt, chỉ rõ:\n'
        "  1) Cách đặt hai tay & bàn tay (tay trái/tay phải nên nâng cao hay hạ xuống, gập khuỷu tay, cử chỉ ngón tay, đặt lên hông/túi quần/cằm/đạo cụ như thế nào so với Image 1).\n"
        "  2) Cách đặt hai chân & dáng đứng/ngồi (chân nào bước lên/sang ngang, co đầu gối hay duỗi thẳng, xoay hông/vai hướng nào).\n"
        "  3) Hướng nghiêng đầu, hướng mặt & ánh mắt (đặc biệt giải thích rõ nếu điểm chi tiết tư thế hoặc độ khớp khung xương bị trừ).\n"
        "Nếu Image 2 không có người hoặc sai số người, hãy nêu rõ những gì thấy trong Image 2 và hướng dẫn mọi người đứng vào vị trí phù hợp.\n"
        "Không bịa chi tiết không có trong ảnh; không trả về markdown hay giải thích ngoài JSON."
    )
    payload = {
        "model": config.vlm_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "text", "text": f"{img1_desc}:"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{vlm_prev_b64}"}},
                    {"type": "text", "text": "Image 2 (user captured photograph):"},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{vlm_cap_b64}"}},
                ],
            }
        ],
        "response_format": {"type": "json_object"},
        "chat_template_kwargs": {"enable_thinking": False},
        "max_tokens": 512,
    }
    res = await client.post(f"{config.router_url}/v1/chat/completions", json=payload, timeout=180.0)
    _raise_with_detail(res, "vlm_similarity_coaching")
    content = res.json()["choices"][0]["message"]["content"]
    return _parse_coaching_json(content)


def _compute_hybrid_yolo_similarity(
    preview_bytes: bytes,
    captured_bytes: bytes,
    expected_people: int | None,
) -> tuple[float | None, dict[str, Any]]:
    """Extracts CPU YOLO11n-pose skeletons for preview & capture and computes geometric score."""
    max_ppl = max(1, min(4, int(expected_people or 4)))
    ref_skel = extract_skeleton_from_bytes(
        preview_bytes,
        model_name=config.yolo_pose_model,
        device=config.yolo_pose_device,
        max_people=max_ppl,
    )
    cap_skel = extract_skeleton_from_bytes(
        captured_bytes,
        model_name=config.yolo_pose_model,
        device=config.yolo_pose_device,
        max_people=max_ppl,
    )
    return compute_yolo_pose_score(
        ref_skel,
        cap_skel,
        tolerance_deg=config.skeleton_angle_tolerance_deg,
    )


async def evaluate_capture_similarity(
    preview_bytes: bytes,
    captured_bytes: bytes,
    expected_people: int | None = None,
    reference_mode: str = "composite",
) -> CaptureSimilarityResponse:
    """Scores pose-only similarity (50% YOLO Pose + 50% System-1 Pure Pose) + VLM coaching."""
    if not preview_bytes or not captured_bytes:
        raise HTTPException(status_code=422, detail="Both preview_image and captured_image are required.")

    mode = "pose_template" if str(reference_mode or "").strip().lower() == "pose_template" else "composite"

    t_total = time.perf_counter()
    client = get_http_client()
    model_ready_wait_sec = await ensure_model_ready(client, config.sys1_model)

    t0 = time.perf_counter()
    prev_b64, cap_b64 = await asyncio.to_thread(
        _prepare_similarity_images, preview_bytes, captured_bytes, config.similarity_max_edge
    )
    preprocess_sec = round(time.perf_counter() - t0, 3)

    img1_label = (
        "Image 1 (target pose template — compare ONLY human body pose, limb angles, head/gaze, and hand gestures; ignore its studio background):"
        if mode == "pose_template"
        else "Image 1 (target AI preview composite — compare ONLY human body pose, limb angles, head/gaze, and hand gestures; ignore background, lighting, clothing, and crop):"
    )
    if expected_people is not None:
        noun = "person" if expected_people == 1 else "people"
        count_instruction = (
            f"Look ONLY at Image 2 (the user captured photograph). Focus on the main foreground/midground subjects "
            f"(ignore paintings, posters, mirrors/reflections, or tiny distant background passersby). "
            f"Are there {expected_people} main human {noun} visible in Image 2?"
        )
        count_criteria = {
            "yes": f"There are {expected_people} main human {noun} clearly visible in Image 2",
            "no": f"No person visible, or clearly fewer or more than {expected_people} main people in Image 2",
        }
    else:
        count_instruction = (
            "Compare the number of main foreground/midground people in Image 2 against Image 1 "
            "(ignore reflections, posters, or tiny distant passersby). "
            "Does Image 2 contain the same number of main subjects as Image 1?"
        )
        count_criteria = {
            "yes": "Image 2 shows the same number of main subjects as Image 1",
            "no": "No person visible, fewer subjects, or extra subjects in Image 2",
        }

    payload = {
        "model": config.sys1_model,
        "state": {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": img1_label},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{prev_b64}"}},
                        {"type": "text", "text": "Image 2 (user captured photograph):"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{cap_b64}"}},
                    ],
                }
            ]
        },
        "questions": {
            "has_person_in_captured": {
                "type": "choice",
                "instructions": (
                    "Look ONLY at Image 2 (the user captured photograph). Ignore Image 1 completely. "
                    "Is at least one real human person clearly visible in Image 2 (not an empty backdrop, room, or scenery)?"
                ),
                "criteria": {
                    "yes": "At least one real person is clearly visible in Image 2",
                    "no": "Empty scene/background with no visible person in Image 2",
                },
            },
            "subject_count_match": {
                "type": "choice",
                "instructions": count_instruction,
                "criteria": count_criteria,
            },
            "pose_alignment": {
                "type": "score",
                "instructions": (
                    "Compare ONLY human body posture in Image 2 against Image 1: torso tilt, shoulder level, "
                    "left/right arm placement & elbow bends, and leg/knee stance. "
                    "Do NOT evaluate background, lighting, clothing, or shot framing/distance. "
                    "If no person is visible in Image 2, you MUST score 0."
                ),
                "criteria": [
                    "No person visible in Image 2, or completely different body/limb pose",
                    "Roughly similar stance but major arm, torso, or leg position differences",
                    "Good body and limb alignment with minor arm or leg angle differences",
                    "Near-identical torso, shoulder, arm, and leg posture",
                ],
            },
            "pose_details": {
                "type": "score",
                "instructions": (
                    "Compare ONLY fine pose details in Image 2 against Image 1: head tilt, face direction, "
                    "eye gaze direction, hand/finger gestures (e.g. peace sign, chin rest, open palm, holding pose), "
                    "and naturalness of poise. Ignore background, lighting, clothing, and camera framing completely. "
                    "If no person is visible in Image 2, you MUST score 0."
                ),
                "criteria": [
                    "No person visible in Image 2, or completely different head direction and hand gestures",
                    "Basic posture present, but head/gaze direction or hand gestures clearly differ",
                    "Mostly matching head angle, gaze, and hand gestures with minor differences",
                    "Near-identical head tilt, gaze direction, hand/finger gestures, and poise",
                ],
            },
        },
    }

    t_yolo = time.perf_counter()
    yolo_pose_score: float | None = None
    yolo_detail: dict[str, Any] = {}
    try:
        yolo_pose_score, yolo_detail = await asyncio.to_thread(
            _compute_hybrid_yolo_similarity, preview_bytes, captured_bytes, expected_people
        )
    except RuntimeError as exc:
        yolo_detail = {"reason": "yolo_unavailable", "message": str(exc)}
    except Exception as exc:
        yolo_detail = {"reason": "yolo_error", "message": str(exc)}
    yolo_pose_sec = round(time.perf_counter() - t_yolo, 3)

    t0 = time.perf_counter()
    res = await client.post(f"{config.router_url}/v1/systemone", json=payload, timeout=180.0)
    retried_at_smaller_size = False
    if _is_context_overflow(res) and config.similarity_retry_edge < config.similarity_max_edge:
        print(f"[PosePlugin] Similarity request exceeded model token capacity; retrying at {config.similarity_retry_edge}px", flush=True)
        prev_b64, cap_b64 = await asyncio.to_thread(
            _prepare_similarity_images, preview_bytes, captured_bytes, config.similarity_retry_edge
        )
        payload["state"]["messages"][0]["content"][1]["image_url"]["url"] = f"data:image/jpeg;base64,{prev_b64}"
        payload["state"]["messages"][0]["content"][3]["image_url"]["url"] = f"data:image/jpeg;base64,{cap_b64}"
        retried_at_smaller_size = True
        res = await client.post(f"{config.router_url}/v1/systemone", json=payload, timeout=180.0)
    _raise_with_detail(res, "systemone_similarity")
    inference_sec = round(time.perf_counter() - t0, 3)

    answers = dict(res.json().get("answers", {}))
    has_person = _choice_matches(
        answers.get("has_person_in_captured"),
        expected="yes",
        min_prob=config.similarity_person_min_prob,
    )
    subject_count_match = has_person and _choice_matches(
        answers.get("subject_count_match"),
        expected="yes",
        min_prob=config.similarity_count_min_prob,
    )

    sys1_major_pct = _extract_expected_pct(answers.get("pose_alignment"))
    pose_details_pct = _extract_expected_pct(answers.get("pose_details"))
    sys1_pose_score = round((0.65 * sys1_major_pct) + (0.35 * pose_details_pct), 1)

    if yolo_pose_score is not None:
        hybrid_pose_score = round((0.50 * yolo_pose_score) + (0.50 * sys1_pose_score), 1)
    else:
        hybrid_pose_score = sys1_pose_score

    gate_reason: str | None = None
    if not has_person:
        sys1_major_pct = 0.0
        pose_details_pct = 0.0
        sys1_pose_score = 0.0
        if yolo_pose_score is not None:
            yolo_pose_score = 0.0
        hybrid_pose_score = 0.0
        weighted_score = 0.0
        passed = False
        gate_reason = "no_person_detected"
    elif not subject_count_match:
        hybrid_pose_score = round(min(hybrid_pose_score, 35.0), 1)
        weighted_score = round(min(hybrid_pose_score, 45.0), 1)
        passed = False
        gate_reason = "subject_count_mismatch"
    else:
        weighted_score = hybrid_pose_score
        passed = (
            weighted_score >= config.similarity_pass_threshold
            and sys1_pose_score >= config.similarity_pose_min_threshold
        )
        if not passed and weighted_score >= config.similarity_pass_threshold:
            gate_reason = "pose_below_minimum"

    if yolo_detail:
        answers["yolo_pose_detail"] = yolo_detail

    t_vlm = time.perf_counter()
    coaching_title: str | None = None
    coaching_tips: list[str] = []
    try:
        coaching_title, coaching_tips = await generate_similarity_coaching_vlm(
            client,
            preview_bytes,
            captured_bytes,
            score_pct=weighted_score,
            passed=passed,
            pose_pct=sys1_major_pct,
            pose_details_pct=pose_details_pct,
            yolo_pose_pct=yolo_pose_score,
            sys1_pose_pct=sys1_pose_score,
            has_person=has_person,
            subject_count_match=subject_count_match,
            expected_people=expected_people,
            mode=mode,
        )
    except Exception as exc:
        print(f"[PosePlugin Warn] VLM similarity coaching skipped ({exc})", flush=True)
    vlm_coaching_sec = round(time.perf_counter() - t_vlm, 3)

    return CaptureSimilarityResponse(
        similarity_score=weighted_score,
        passed=passed,
        threshold=config.similarity_pass_threshold,
        breakdown=SimilarityBreakdown(
            pose_alignment=hybrid_pose_score,
            yolo_pose=yolo_pose_score,
            sys1_pose=sys1_pose_score,
            pose_details=pose_details_pct,
        ),
        has_person=has_person,
        subject_count_match=subject_count_match,
        gate_reason=gate_reason,
        reference_mode=mode,
        coaching_title=coaching_title,
        coaching_tips=coaching_tips,
        raw_answers=answers,
        timings_sec={
            "preprocess": preprocess_sec,
            "yolo_pose": yolo_pose_sec,
            "preload_wait": model_ready_wait_sec,
            "inference": inference_sec,
            "vlm_coaching": vlm_coaching_sec,
            "retried_at_smaller_size": int(retried_at_smaller_size),
            "image_edge_used": config.similarity_retry_edge if retried_at_smaller_size else config.similarity_max_edge,
            "total": round(time.perf_counter() - t_total, 3),
        },
    )


# ==============================================================================
# AI Latency Benchmark Persistence & Reporting (PostgreSQL `ai_benchmarks`)
# ==============================================================================

AI_BENCHMARKS_DDL = """
CREATE TABLE IF NOT EXISTS ai_benchmarks (
  id BIGSERIAL PRIMARY KEY,
  run_id TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'benchmark_tool',
  stage TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ok',
  http_status INTEGER,
  total_ms DOUBLE PRECISION NOT NULL,
  server_total_ms DOUBLE PRECISION,
  breakdown_ms JSONB NOT NULL DEFAULT '{}'::jsonb,
  model_info JSONB NOT NULL DEFAULT '{}'::jsonb,
  meta JSONB NOT NULL DEFAULT '{}'::jsonb,
  error_message TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ai_benchmarks_stage_created
  ON ai_benchmarks (stage, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_benchmarks_run_id
  ON ai_benchmarks (run_id);
"""

_benchmark_table_ready = False
_benchmark_table_lock = asyncio.Lock()


async def ensure_benchmark_table(pool: AsyncConnectionPool | None = None) -> None:
    global _benchmark_table_ready
    if _benchmark_table_ready:
        return
    async with _benchmark_table_lock:
        if _benchmark_table_ready:
            return
        db_pool = pool or await get_db_pool()
        async with db_pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(AI_BENCHMARKS_DDL)
        _benchmark_table_ready = True


def _timings_sec_to_ms(timings_sec: dict[str, Any] | None) -> tuple[float | None, dict[str, float]]:
    if not isinstance(timings_sec, dict):
        return None, {}
    breakdown_ms: dict[str, float] = {}
    for key, val in timings_sec.items():
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if key in ("retried_at_smaller_size", "image_edge_used"):
                continue
            breakdown_ms[key] = round(float(val) * 1000.0, 2)
    return breakdown_ms.get("total"), breakdown_ms


async def record_ai_benchmark(
    *,
    stage: str,
    total_ms: float,
    status: str = "ok",
    http_status: int = 200,
    server_total_ms: float | None = None,
    breakdown_ms: dict[str, Any] | None = None,
    model_info: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
    error_message: str | None = None,
    source: str = "live",
    run_id: str | None = None,
) -> None:
    if source == "live" and not getattr(config, "enable_live_benchmarks", True):
        return
    try:
        pool = await get_db_pool()
        await ensure_benchmark_table(pool)
        effective_run_id = run_id or f"live-{uuid.uuid4().hex[:12]}"
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO ai_benchmarks (
                        run_id, source, stage, status, http_status,
                        total_ms, server_total_ms, breakdown_ms, model_info, meta, error_message
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s);
                    """,
                    (
                        effective_run_id,
                        source,
                        stage,
                        status,
                        http_status,
                        round(float(total_ms), 2),
                        round(float(server_total_ms), 2) if server_total_ms is not None else None,
                        json.dumps(breakdown_ms or {}),
                        json.dumps(model_info or {}),
                        json.dumps(meta or {}),
                        str(error_message)[:1000] if error_message else None,
                    ),
                )
    except Exception as exc:
        print(f"[PosePlugin Warn] Benchmark logging skipped ({exc})", flush=True)


async def _run_benchmarked_stage(
    stage: str,
    model_info: dict[str, Any],
    meta: dict[str, Any],
    fn: Any,
) -> Any:
    t0 = time.perf_counter()
    try:
        result, extra_meta, timings = await fn()
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        server_total_ms, breakdown_ms = _timings_sec_to_ms(timings)
        await record_ai_benchmark(
            stage=stage,
            total_ms=total_ms,
            status="ok",
            http_status=200,
            server_total_ms=server_total_ms if server_total_ms is not None else total_ms,
            breakdown_ms=breakdown_ms,
            model_info=model_info,
            meta={**meta, **extra_meta},
            source="live",
        )
        return result
    except HTTPException as exc:
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        err_msg = exc.detail.get("message") if isinstance(exc.detail, dict) else str(exc.detail)
        await record_ai_benchmark(
            stage=stage,
            total_ms=total_ms,
            status="error",
            http_status=exc.status_code,
            model_info=model_info,
            meta=meta,
            error_message=err_msg,
            source="live",
        )
        raise
    except Exception as exc:
        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        await record_ai_benchmark(
            stage=stage,
            total_ms=total_ms,
            status="error",
            http_status=500,
            model_info=model_info,
            meta=meta,
            error_message=str(exc),
            source="live",
        )
        raise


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

    async def _run() -> tuple[ImageValidationResponse, dict[str, Any], dict[str, float]]:
        t_start = time.perf_counter()
        client = get_http_client()
        preload_wait_sec = await ensure_model_ready(client, config.sys1_model)
        t_prep = time.perf_counter()
        img_b64 = await asyncio.to_thread(
            lambda: base64.b64encode(
                normalize_to_jpeg_bytes(img_bytes, quality=85, max_edge=config.upload_validate_max_edge)
            ).decode()
        )
        preprocess_sec = round(time.perf_counter() - t_prep, 3)
        questions = {
            "valid": {"type": "choice", "instructions": "Is this a readable, clear, real photograph?",
                      "criteria": {"yes": "Readable photograph", "no": "Blank, corrupt, or unreadable"}},
            "usability": {"type": "score", "instructions": "Rate visibility, sharpness, and usable content.",
                          "criteria": ["Unusable", "Poor visibility", "Usable", "Very clear"]},
        }
        if kind == "background":
            questions["has_people"] = {
                "type": "choice",
                "instructions": "Is ANY real person (not a painting, poster, mannequin, statue, reflection, or tiny distant passerby) visible in the foreground or midground of this background?",
                "criteria": {"yes": "Real person visible in foreground or midground", "no": "No real person in foreground or midground"},
            }
        else:
            questions["people_count_match"] = {
                "type": "choice",
                "instructions": f"Count the visible people carefully. Are there EXACTLY {people_count} people (not fewer or more)?",
                "criteria": {"yes": f"Exactly {people_count} people", "no": "Wrong number of people"},
            }
            questions["full_body_visible"] = {
                "type": "choice",
                "instructions": "For EVERY person, is their body clearly visible from head to at least lower legs/feet without major torso or head cropping (minor foot obstruction by grass, long dress, or bottom edge is acceptable)?",
                "criteria": {"yes": "Every person clearly visible from head to lower legs/feet", "no": "At least one person has head, torso, or legs heavily cropped or occluded"},
            }

        payload = {
            "model": config.sys1_model,
            "state": "",
            "images": [f"data:image/jpeg;base64,{img_b64}"],
            "questions": questions,
        }
        t_inf = time.perf_counter()
        res = await client.post(f"{config.router_url}/v1/systemone", json=payload, timeout=120.0)
        _raise_with_detail(res, "systemone_validate")
        inference_sec = round(time.perf_counter() - t_inf, 3)
        answers = res.json().get("answers") or {}

        def yes(key: str) -> bool:
            return _choice_matches(answers.get(key), expected="yes", min_prob=config.sys1_choice_min_prob)

        score = round(_extract_expected_score(answers.get("usability"), default=0.0), 2)
        issues: list[str] = []
        if not yes("valid"):
            issues.append("AI không thể xác nhận ảnh rõ nét và hợp lệ.")
        if score < config.upload_usability_min_score:
            issues.append("Ảnh quá mờ, tối hoặc khó sử dụng.")
        if kind == "background":
            if not _choice_matches(answers.get("has_people"), expected="no", min_prob=config.sys1_choice_min_prob):
                issues.append("Ảnh nền có người hoặc AI không thể xác nhận nền trống.")
        else:
            if not yes("people_count_match"):
                issues.append(f"Ảnh cần có đúng {people_count} người.")
            if not yes("full_body_visible"):
                issues.append("Cần nhìn rõ toàn thân tất cả mọi người từ đầu đến chân.")
        out = ImageValidationResponse(valid=not issues, usability_score=score, issues=issues)
        timings = {
            "preprocess": preprocess_sec,
            "preload_wait": float(preload_wait_sec or 0.0),
            "inference": inference_sec,
            "total": round(time.perf_counter() - t_start, 3),
        }
        return out, {"valid": out.valid, "usability_score": out.usability_score}, timings

    return await _run_benchmarked_stage(
        "stage0_validate",
        {"sys1": config.sys1_model},
        {"kind": kind, "people_count": people_count},
        _run,
    )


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

    async def _run() -> tuple[Stage1CandidatesResponse, dict[str, Any], dict[str, float]]:
        res = await run_stage1_candidates(
            bg_bytes=bg_bytes,
            subj_bytes=subj_bytes,
            people_count=people_count,
            target_style=target_style,
            top_k=top_k,
            include_pose_images=include_pose_images,
        )
        return res, {"candidate_count": len(res.candidate_poses)}, res.timings_sec

    return await _run_benchmarked_stage(
        "stage1_candidates",
        {"vlm": config.vlm_model, "embed": config.embed_model, "rerank": config.rerank_model},
        {"people_count": people_count, "target_style": target_style, "top_k": top_k},
        _run,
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
            print(f"[PosePlugin] Invalid analysis_json: {exc}", flush=True)
            raise HTTPException(status_code=422, detail="Invalid analysis payload.") from exc

    async def _run() -> tuple[Stage2PreviewResponse, dict[str, Any], dict[str, float]]:
        res = await run_stage2_preview(
            bg_bytes=bg_bytes,
            subj_bytes=subj_bytes,
            selected_pose_filename=selected_pose_filename,
            analysis=parsed_analysis,
            target_style=target_style,
            cfg_scale=cfg_scale,
            steps=steps,
            max_edge=max_edge,
        )
        return res, {}, res.timings_sec

    return await _run_benchmarked_stage(
        "stage2_preview",
        {"image_edit": "router:/v1/images/edits"},
        {
            "selected_pose_filename": selected_pose_filename,
            "target_style": target_style,
            "steps": steps,
            "max_edge": max_edge,
        },
        _run,
    )


@pose_router.post("/similarity", response_model=CaptureSimilarityResponse)
async def stage3_similarity_endpoint(
    preview_image: UploadFile = File(...),
    captured_image: UploadFile = File(...),
    expected_people: int | None = Form(None),
    reference_mode: str = Form("composite"),
):
    """Stage 3: Score similarity (0-100%) between the generated preview and user's captured photo."""
    if expected_people is not None and not (1 <= expected_people <= 4):
        raise HTTPException(status_code=422, detail="expected_people must be between 1 and 4.")
    preview_bytes = await preview_image.read()
    captured_bytes = await captured_image.read()

    async def _run() -> tuple[CaptureSimilarityResponse, dict[str, Any], dict[str, float]]:
        res = await evaluate_capture_similarity(
            preview_bytes=preview_bytes,
            captured_bytes=captured_bytes,
            expected_people=expected_people,
            reference_mode=reference_mode,
        )
        return (
            res,
            {
                "similarity_score": res.similarity_score,
                "passed": res.passed,
                "gate_reason": res.gate_reason,
            },
            res.timings_sec,
        )

    return await _run_benchmarked_stage(
        "stage3_similarity",
        {"sys1": config.sys1_model, "vlm": config.vlm_model},
        {"expected_people": expected_people, "reference_mode": reference_mode},
        _run,
    )


# ==============================================================================
# STAGE 2.5 / REALTIME: YOLO11n-Pose Skeleton Extraction & System-1 Validate
# ==============================================================================


async def evaluate_skeleton_alignment(
    reference_skeleton: dict[str, Any],
    live_skeleton: dict[str, Any],
    expected_people: int | None = None,
) -> SkeletonValidateResponse:
    """Uses System-1 (/v1/systemone) + tolerant angle bounds on two YOLO skeletons."""
    t_total = time.perf_counter()
    ref_persons = reference_skeleton.get("persons") or []
    live_persons = live_skeleton.get("persons") or []

    if not live_persons or not ref_persons:
        group_status = {grp: False for grp in BONE_GROUPS}
        empty_bones = map_group_status_to_bones(group_status)
        return SkeletonValidateResponse(
            person_detected=bool(live_persons),
            expected_people=expected_people,
            detected_people=len(live_persons),
            group_status=group_status,
            bone_status=empty_bones,
            person_bone_status=[dict(empty_bones) for _ in ref_persons],
            live_person_bone_status=[dict(empty_bones) for _ in live_persons],
            all_correct=False,
            raw_answers={},
            timings_sec={"total": round(time.perf_counter() - t_total, 3)},
        )

    matched_pairs = match_live_to_reference_persons(ref_persons, live_persons)
    matched_by_ref = {r_idx: l_idx for r_idx, l_idx in matched_pairs}

    t_prep = time.perf_counter()
    ref_img_b64, live_img_b64, summary_text = await asyncio.to_thread(
        summarize_skeleton_comparison, reference_skeleton, live_skeleton, matched_pairs
    )
    prep_sec = round(time.perf_counter() - t_prep, 3)

    tolerance_note = (
        f"Allow generous tolerance (+/-{int(round(config.skeleton_angle_tolerance_deg))} degrees natural angle difference "
        "and standing distance/scale variation). Answer 'no' ONLY when the limb orientation or bend is clearly wrong. "
        "Do NOT fail just because fewer people are currently standing in frame."
    )

    questions = {
        "head_torso_ok": {
            "type": "choice",
            "instructions": (
                f"{summary_text}\n{tolerance_note}\n"
                "Compare the head, shoulders, and torso tilt (cyan segments) for matched people in Image 2 vs Image 1."
            ),
            "criteria": {
                "yes": "Head/torso posture roughly matches Image 1 within ~10-15 deg tolerance",
                "no": "Head or torso orientation clearly differs from Image 1",
            },
        },
        "left_arm_ok": {
            "type": "choice",
            "instructions": (
                f"{summary_text}\n{tolerance_note}\n"
                "Compare ONLY the LEFT arm (blue segments: shoulder-elbow-wrist) for matched people in Image 2 vs Image 1."
            ),
            "criteria": {
                "yes": "Left arm direction and bend roughly match Image 1 within tolerance",
                "no": "Left arm direction or elbow bend clearly differs from Image 1",
            },
        },
        "right_arm_ok": {
            "type": "choice",
            "instructions": (
                f"{summary_text}\n{tolerance_note}\n"
                "Compare ONLY the RIGHT arm (orange segments: shoulder-elbow-wrist) for matched people in Image 2 vs Image 1."
            ),
            "criteria": {
                "yes": "Right arm direction and bend roughly match Image 1 within tolerance",
                "no": "Right arm direction or elbow bend clearly differs from Image 1",
            },
        },
        "left_leg_ok": {
            "type": "choice",
            "instructions": (
                f"{summary_text}\n{tolerance_note}\n"
                "Compare ONLY the LEFT leg (purple segments: hip-knee-ankle) for matched people in Image 2 vs Image 1. "
                "If legs are not shown in Image 1, answer yes."
            ),
            "criteria": {
                "yes": "Left leg stance/bend roughly matches Image 1 (or legs not shown in Image 1)",
                "no": "Left leg position or knee bend clearly differs from Image 1",
            },
        },
        "right_leg_ok": {
            "type": "choice",
            "instructions": (
                f"{summary_text}\n{tolerance_note}\n"
                "Compare ONLY the RIGHT leg (yellow segments: hip-knee-ankle) for matched people in Image 2 vs Image 1. "
                "If legs are not shown in Image 1, answer yes."
            ),
            "criteria": {
                "yes": "Right leg stance/bend roughly matches Image 1 (or legs not shown in Image 1)",
                "no": "Right leg position or knee bend clearly differs from Image 1",
            },
        },
    }

    client = get_http_client()
    preload_wait_sec = await ensure_model_ready(client, config.skeleton_validate_model)

    payload = {
        "model": config.skeleton_validate_model,
        "state": {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Image 1 (reference pose skeleton):"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{ref_img_b64}"}},
                        {"type": "text", "text": "Image 2 (live user camera skeleton):"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{live_img_b64}"}},
                    ],
                }
            ]
        },
        "questions": questions,
    }

    t_inf = time.perf_counter()
    res = await client.post(f"{config.router_url}/v1/systemone", json=payload, timeout=60.0)
    _raise_with_detail(res, "systemone_skeleton")
    inference_sec = round(time.perf_counter() - t_inf, 3)

    answers = res.json().get("answers") or {}
    min_prob = config.skeleton_choice_min_prob
    tol_deg = config.skeleton_angle_tolerance_deg

    model_group_ok = {
        grp: _choice_matches(answers.get(f"{grp}_ok"), expected="yes", min_prob=min_prob)
        for grp in BONE_GROUPS
    }

    person_group_statuses: list[dict[str, bool]] = []
    person_bone_status: list[dict[str, bool]] = []
    live_bone_by_idx: dict[int, dict[str, bool]] = {}
    for r_idx, ref_person in enumerate(ref_persons):
        l_idx = matched_by_ref.get(r_idx)
        if l_idx is None:
            p_status = {grp: False for grp in BONE_GROUPS}
        else:
            live_person = live_persons[l_idx]
            ref_vis = visible_bone_groups_for_person(ref_person)
            live_vis = visible_bone_groups_for_person(live_person)
            deltas = evaluate_group_angle_deltas(ref_person, live_person)
            p_status = {}
            for grp in BONE_GROUPS:
                if not ref_vis.get(grp, False):
                    p_status[grp] = True
                elif not live_vis.get(grp, False):
                    p_status[grp] = False
                elif deltas.get(grp) is not None and float(deltas[grp]) <= tol_deg:
                    p_status[grp] = True
                else:
                    p_status[grp] = model_group_ok[grp]
        person_group_statuses.append(p_status)
        mapped_bones = map_group_status_to_bones(p_status)
        person_bone_status.append(mapped_bones)
        if l_idx is not None:
            live_bone_by_idx[l_idx] = mapped_bones

    default_false_bones = map_group_status_to_bones({grp: False for grp in BONE_GROUPS})
    live_person_bone_status = [
        live_bone_by_idx.get(l_idx, dict(default_false_bones))
        for l_idx in range(len(live_persons))
    ]

    group_status = {
        grp: all(p[grp] for p in person_group_statuses)
        for grp in BONE_GROUPS
    }
    bone_status = map_group_status_to_bones(group_status)
    all_correct = all(group_status.values())

    return SkeletonValidateResponse(
        person_detected=True,
        expected_people=expected_people,
        detected_people=len(live_persons),
        group_status=group_status,
        bone_status=bone_status,
        person_bone_status=person_bone_status,
        live_person_bone_status=live_person_bone_status,
        all_correct=all_correct,
        raw_answers=answers,
        timings_sec={
            "preprocess": prep_sec,
            "preload_wait": float(preload_wait_sec or 0.0),
            "inference": inference_sec,
            "total": round(time.perf_counter() - t_total, 3),
        },
    )


@pose_router.post("/pose-skeleton", response_model=PoseSkeletonResponse)
async def pose_skeleton_endpoint(
    image: UploadFile = File(...),
    people_count: int | None = Form(None),
):
    """Extracts 17-keypoint COCO skeleton(s) using YOLO11n-pose on CPU."""
    if people_count is not None and not (1 <= people_count <= 4):
        raise HTTPException(status_code=422, detail="people_count must be between 1 and 4.")
    img_bytes = await image.read()
    if not img_bytes or len(img_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image must be 1 byte to 10 MB")

    t0 = time.perf_counter()
    try:
        result = await asyncio.to_thread(
            extract_skeleton_from_bytes,
            img_bytes,
            model_name=config.yolo_pose_model,
            device=config.yolo_pose_device,
            max_people=people_count or 4,
        )
    except ValueError as exc:
        print(f"[PosePlugin] pose-skeleton invalid input: {exc}", flush=True)
        raise HTTPException(status_code=422, detail="Invalid image input.") from exc
    except RuntimeError as exc:
        print(f"[PosePlugin] pose-skeleton runtime error: {exc}", flush=True)
        raise HTTPException(
            status_code=503,
            detail={"message": "Pose skeleton service is temporarily unavailable.", "code": "POSE_SERVICE_UNAVAILABLE"},
        ) from exc

    return PoseSkeletonResponse(
        image_width=result["image_width"],
        image_height=result["image_height"],
        person_count=result["person_count"],
        persons=result["persons"],
        bones=result["bones"],
        timings_sec={"total": round(time.perf_counter() - t0, 3)},
    )


@pose_router.post("/validate-skeleton", response_model=SkeletonValidateResponse)
async def validate_skeleton_endpoint(
    reference_skeleton_json: str = Form(...),
    live_skeleton_json: str = Form(...),
    people_count: int | None = Form(None),
):
    """Validates live camera skeleton against reference preview skeleton using System-1."""
    if people_count is not None and not (1 <= people_count <= 4):
        raise HTTPException(status_code=422, detail="people_count must be between 1 and 4.")
    try:
        ref_skeleton = json.loads(reference_skeleton_json)
        live_skeleton = json.loads(live_skeleton_json)
    except json.JSONDecodeError as exc:
        print(f"[PosePlugin] Invalid skeleton JSON: {exc}", flush=True)
        raise HTTPException(status_code=422, detail="Invalid skeleton payload.") from exc

    if not isinstance(ref_skeleton, dict) or not isinstance(live_skeleton, dict):
        raise HTTPException(status_code=422, detail="Skeleton payloads must be JSON objects.")

    return await evaluate_skeleton_alignment(
        reference_skeleton=ref_skeleton,
        live_skeleton=live_skeleton,
        expected_people=people_count,
    )


@pose_router.get("/benchmarks")
async def get_benchmarks_endpoint(
    stage: str | None = None,
    source: str | None = None,
    run_id: str | None = None,
    limit: int = 50,
):
    """Returns aggregated AI latency statistics and recent rows from `ai_benchmarks`."""
    clamped_limit = max(1, min(200, limit))
    clauses: list[str] = []
    params: list[Any] = []
    if stage:
        clauses.append("stage = %s")
        params.append(stage.strip())
    if source:
        clauses.append("source = %s")
        params.append(source.strip())
    if run_id:
        clauses.append("run_id = %s")
        params.append(run_id.strip())
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    pool = await get_db_pool()
    await ensure_benchmark_table(pool)
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                SELECT
                    stage,
                    COUNT(*)::int AS total_runs,
                    COUNT(*) FILTER (WHERE status = 'ok')::int AS ok_runs,
                    COUNT(*) FILTER (WHERE status <> 'ok')::int AS error_runs,
                    ROUND(AVG(total_ms)::numeric, 2)::float AS avg_ms,
                    ROUND(MIN(total_ms)::numeric, 2)::float AS min_ms,
                    ROUND((PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY total_ms))::numeric, 2)::float AS p95_ms,
                    ROUND(MAX(total_ms)::numeric, 2)::float AS max_ms
                FROM ai_benchmarks
                {where_sql}
                GROUP BY stage
                ORDER BY stage;
                """,
                tuple(params),
            )
            summary_rows = await cur.fetchall()

            await cur.execute(
                f"""
                SELECT id, run_id, source, stage, status, http_status,
                       total_ms, server_total_ms, breakdown_ms, model_info, meta, error_message, created_at
                FROM ai_benchmarks
                {where_sql}
                ORDER BY created_at DESC, id DESC
                LIMIT %s;
                """,
                (*params, clamped_limit),
            )
            recent_rows = await cur.fetchall()

    return {
        "summary": [
            {
                "stage": r[0],
                "total_runs": r[1],
                "ok_runs": r[2],
                "error_runs": r[3],
                "avg_ms": r[4],
                "min_ms": r[5],
                "p95_ms": r[6],
                "max_ms": r[7],
            }
            for r in summary_rows
        ],
        "recent": [
            {
                "id": r[0],
                "run_id": r[1],
                "source": r[2],
                "stage": r[3],
                "status": r[4],
                "http_status": r[5],
                "total_ms": r[6],
                "server_total_ms": r[7],
                "breakdown_ms": r[8],
                "model_info": r[9],
                "meta": r[10],
                "error_message": r[11],
                "created_at": r[12].isoformat() if hasattr(r[12], "isoformat") else r[12],
            }
            for r in recent_rows
        ],
    }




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
            "yolo_pose": config.yolo_pose_model,
            "skeleton_validate": config.skeleton_validate_model,
        },
        "upload_usability_min_score": config.upload_usability_min_score,
        "upload_validate_max_edge": config.upload_validate_max_edge,
        "sys1_choice_min_prob": config.sys1_choice_min_prob,
        "rag_max_cosine_distance": config.rag_max_cosine_distance,
        "rerank_min_score": config.rerank_min_score,
        "similarity_pass_threshold": config.similarity_pass_threshold,
        "similarity_pose_min_threshold": config.similarity_pose_min_threshold,
        "similarity_person_min_prob": config.similarity_person_min_prob,
        "model_warmup": {"status": "on-demand", "models": dict(_model_readiness_state)},
        "similarity_max_edge": config.similarity_max_edge,
        "similarity_retry_edge": config.similarity_retry_edge,
    }

# Standalone app fallback if run independently via `uvicorn pose_pipeline_plugin:app`
@asynccontextmanager
async def _standalone_lifespan(app: FastAPI):
    await startup_resources()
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
