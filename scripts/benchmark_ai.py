#!/usr/bin/env python3
"""AI Latency Benchmark Tool for PoseXimi (`ai_benchmarks` PostgreSQL table).

Usage examples:
  python scripts/benchmark_ai.py --iterations 3 --stages stage0,stage1,stage3
  python scripts/benchmark_ai.py --base-url http://127.0.0.1:8001 --bg bg.jpg --subject subj.jpg --iterations 2
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import psycopg
from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parents[1]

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


def load_env_fallback() -> None:
    for env_path in (ROOT_DIR / ".env", Path("/root/.env")):
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def make_synthetic_jpeg(label: str, color: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (640, 480), color)
    draw = ImageDraw.Draw(img)
    if label in ("subject", "captured"):
        # Draw a simple human silhouette so synthetic runs exercise realistic pixels.
        draw.ellipse((285, 90, 355, 160), fill=(235, 200, 175))
        draw.rectangle((270, 165, 370, 310), fill=(55, 90, 160))
        draw.rectangle((275, 310, 312, 430), fill=(35, 40, 55))
        draw.rectangle((328, 310, 365, 430), fill=(35, 40, 55))
    else:
        draw.rectangle((40, 340, 600, 460), fill=(195, 175, 160))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def load_image_bytes(path_str: str | None, fallback_label: str, fallback_color: tuple[int, int, int]) -> bytes:
    if path_str:
        return Path(path_str).read_bytes()
    return make_synthetic_jpeg(fallback_label, fallback_color)


def extract_timings_ms(payload: Any) -> tuple[float | None, dict[str, float]]:
    if not isinstance(payload, dict):
        return None, {}
    timings_sec = payload.get("timings_sec")
    if not isinstance(timings_sec, dict):
        return None, {}
    breakdown: dict[str, float] = {}
    for k, v in timings_sec.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if k in ("retried_at_smaller_size", "image_edge_used"):
                continue
            breakdown[k] = round(float(v) * 1000.0, 2)
    return breakdown.get("total"), breakdown


def format_summary_table(rows: list[tuple[Any, ...]]) -> str:
    headers = ("Stage", "Runs", "OK", "Err", "Avg (ms)", "Min (ms)", "P95 (ms)", "Max (ms)")
    str_rows = [
        (
            str(r[0]),
            str(r[1]),
            str(r[2]),
            str(r[3]),
            f"{r[4]:.2f}" if r[4] is not None else "-",
            f"{r[5]:.2f}" if r[5] is not None else "-",
            f"{r[6]:.2f}" if r[6] is not None else "-",
            f"{r[7]:.2f}" if r[7] is not None else "-",
        )
        for r in rows
    ]
    widths = [
        max(len(headers[i]), *(len(row[i]) for row in str_rows)) if str_rows else len(headers[i])
        for i in range(len(headers))
    ]
    fmt = " | ".join(f"{{:<{w}}}" if idx == 0 else f"{{:>{w}}}" for idx, w in enumerate(widths))
    sep = "-+-".join("-" * w for w in widths)
    lines = [fmt.format(*headers), sep]
    for row in str_rows:
        lines.append(fmt.format(*row))
    return "\n".join(lines)


def insert_benchmark_row(
    conn: psycopg.Connection,
    *,
    run_id: str,
    stage: str,
    status: str,
    http_status: int | None,
    total_ms: float,
    server_total_ms: float | None,
    breakdown_ms: dict[str, float],
    model_info: dict[str, Any],
    meta: dict[str, Any],
    error_message: str | None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ai_benchmarks (
                run_id, source, stage, status, http_status,
                total_ms, server_total_ms, breakdown_ms, model_info, meta, error_message
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s);
            """,
            (
                run_id,
                "benchmark_tool",
                stage,
                status,
                http_status,
                round(total_ms, 2),
                round(server_total_ms, 2) if server_total_ms is not None else None,
                json.dumps(breakdown_ms),
                json.dumps(model_info),
                json.dumps(meta),
                error_message[:1000] if error_message else None,
            ),
        )
    conn.commit()


def run_benchmark(args: argparse.Namespace) -> int:
    load_env_fallback()
    base_url = args.base_url.rstrip("/")
    db_dsn = args.db_dsn or os.getenv("DB_DSN") or os.getenv("DATABASE_URL") or "postgresql://poseximi:poseximi@127.0.0.1:5432/poseximi"
    run_id = args.run_id or f"bench-{uuid.uuid4().hex[:10]}"
    stages = [s.strip().lower() for s in args.stages.split(",") if s.strip()]

    bg_bytes = load_image_bytes(args.bg, "background", (240, 224, 228))
    subj_bytes = load_image_bytes(args.subject, "subject", (215, 225, 240))
    cap_bytes = load_image_bytes(args.captured, "captured", (220, 230, 240))

    model_info: dict[str, Any] = {}
    with httpx.Client(timeout=httpx.Timeout(600.0, connect=10.0)) as client:
        try:
            health_res = client.get(f"{base_url}/api/v1/health", timeout=10.0)
            if health_res.is_success:
                model_info = health_res.json().get("models", {})
        except Exception as exc:
            print(f"[Benchmark Warn] Could not read /api/v1/health: {exc}", file=sys.stderr)

        with psycopg.connect(db_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(AI_BENCHMARKS_DDL)
            conn.commit()

            discovered_pose = args.pose
            discovered_analysis: dict[str, Any] | None = None
            preview_bytes_for_stage3 = subj_bytes

            for iteration in range(1, args.iterations + 1):
                print(f"[Benchmark] Run {run_id} — iteration {iteration}/{args.iterations}", flush=True)

                for stage_key in stages:
                    stage_name = {
                        "stage0": "stage0_validate",
                        "stage1": "stage1_candidates",
                        "stage2": "stage2_preview",
                        "stage3": "stage3_similarity",
                    }.get(stage_key, stage_key)

                    t0 = time.perf_counter()
                    http_status: int | None = None
                    status = "ok"
                    error_message: str | None = None
                    server_total_ms: float | None = None
                    breakdown_ms: dict[str, float] = {}
                    meta: dict[str, Any] = {"iteration": iteration, "people": args.people, "style": args.style}

                    try:
                        if stage_key == "stage0":
                            res = client.post(
                                f"{base_url}/api/v1/validate-upload",
                                data={"kind": "background"},
                                files={"image": ("background.jpg", bg_bytes, "image/jpeg")},
                            )
                        elif stage_key == "stage1":
                            res = client.post(
                                f"{base_url}/api/v1/pose-candidates",
                                data={
                                    "people_count": str(args.people),
                                    "target_style": args.style,
                                    "top_k": str(args.top_k),
                                    "include_pose_images": "true",
                                },
                                files={
                                    "background": ("background.jpg", bg_bytes, "image/jpeg"),
                                    "subject": ("subject.jpg", subj_bytes, "image/jpeg"),
                                },
                            )
                        elif stage_key == "stage2":
                            if not discovered_pose:
                                raise RuntimeError("Stage 2 requires --pose or running stage1 first to pick a pose filename.")
                            form_data = {
                                "selected_pose_filename": discovered_pose,
                                "target_style": args.style,
                            }
                            if discovered_analysis:
                                form_data["analysis_json"] = json.dumps(discovered_analysis)
                            res = client.post(
                                f"{base_url}/api/v1/preview",
                                data=form_data,
                                files={
                                    "background": ("background.jpg", bg_bytes, "image/jpeg"),
                                    "subject": ("subject.jpg", subj_bytes, "image/jpeg"),
                                },
                            )
                        elif stage_key == "stage3":
                            res = client.post(
                                f"{base_url}/api/v1/similarity",
                                data={
                                    "expected_people": str(args.people),
                                    "reference_mode": "composite",
                                },
                                files={
                                    "preview_image": ("preview.jpg", preview_bytes_for_stage3, "image/jpeg"),
                                    "captured_image": ("captured.jpg", cap_bytes, "image/jpeg"),
                                },
                            )
                        else:
                            raise ValueError(f"Unsupported stage key: {stage_key}")

                        http_status = res.status_code
                        payload = res.json() if res.content else {}
                        if res.is_error:
                            status = "error"
                            error_message = json.dumps(payload)[:1000]
                        else:
                            server_total_ms, breakdown_ms = extract_timings_ms(payload)
                            if stage_key == "stage1":
                                cands = payload.get("candidate_poses") or []
                                meta["candidate_count"] = len(cands)
                                if not discovered_pose and cands:
                                    discovered_pose = cands[0].get("filename")
                                if not discovered_analysis:
                                    discovered_analysis = payload.get("analysis")
                            elif stage_key == "stage2" and payload.get("image_b64"):
                                preview_bytes_for_stage3 = base64.b64decode(payload["image_b64"])
                            elif stage_key == "stage3":
                                meta["similarity_score"] = payload.get("similarity_score")
                                meta["passed"] = payload.get("passed")
                    except Exception as exc:
                        status = "error"
                        error_message = str(exc)

                    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    insert_benchmark_row(
                        conn,
                        run_id=run_id,
                        stage=stage_name,
                        status=status,
                        http_status=http_status,
                        total_ms=total_ms,
                        server_total_ms=server_total_ms,
                        breakdown_ms=breakdown_ms,
                        model_info=model_info,
                        meta=meta,
                        error_message=error_message,
                    )
                    print(f"  - {stage_name}: {status} ({total_ms:.2f} ms)", flush=True)

            with conn.cursor() as cur:
                cur.execute(
                    """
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
                    WHERE run_id = %s
                    GROUP BY stage
                    ORDER BY stage;
                    """,
                    (run_id,),
                )
                summary_rows = cur.fetchall()

    print(f"\nBenchmark summary stored in PostgreSQL table `ai_benchmarks` (run_id={run_id}):")
    print(format_summary_table(summary_rows))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Measure PoseXimi AI endpoint latency and store results in PostgreSQL.")
    parser.add_argument("--base-url", default=os.getenv("AI_BENCHMARK_URL", "http://127.0.0.1:8001"))
    parser.add_argument("--db-dsn", default=None, help="PostgreSQL DSN (defaults to DB_DSN/DATABASE_URL env)")
    parser.add_argument("--bg", default=None, help="Path to background JPEG/PNG image")
    parser.add_argument("--subject", default=None, help="Path to subject JPEG/PNG image")
    parser.add_argument("--captured", default=None, help="Path to captured JPEG/PNG image")
    parser.add_argument("--pose", default=None, help="Optional pose template filename for stage2")
    parser.add_argument("--people", type=int, default=1)
    parser.add_argument("--style", default="Casual")
    parser.add_argument("--top-k", type=int, default=12)
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--stages", default="stage0,stage1,stage3", help="Comma-separated: stage0,stage1,stage2,stage3")
    parser.add_argument("--run-id", default=None)
    return parser


if __name__ == "__main__":
    raise SystemExit(run_benchmark(build_parser().parse_args()))
