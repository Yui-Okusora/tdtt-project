import asyncio
import json
import os
import re
from pathlib import Path

import httpx
import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector_async

ROUTER_URL = os.getenv("ROUTER_URL", "http://10.0.40.2:8000")
DB_DSN = os.getenv("DB_DSN", "postgresql://poseximi:poseximidomixi@127.0.0.1:5432/poseximi")
DATASET_DIR = Path(os.getenv("DATASET_DIR", os.path.expanduser("~/labeled_data"))).resolve()
EMBED_MODEL = os.getenv("EMBED_MODEL", "bge-m3")
FORCE_REEMBED = os.getenv("FORCE_REEMBED", "0") == "1"  # Set =1 nếu đổi model embedding

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
REQUIRED_FIELDS = ("count", "shot", "angle", "support")

DDL_SQL = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS pose_templates (
    id              SERIAL PRIMARY KEY,
    rel_image_path  TEXT UNIQUE NOT NULL,
    filename        TEXT NOT NULL,
    category        TEXT NOT NULL,
    image_path      TEXT NOT NULL,
    valid           BOOLEAN NOT NULL DEFAULT TRUE,
    count           SMALLINT NOT NULL,
    shot            TEXT NOT NULL,
    angle           TEXT NOT NULL,
    support         TEXT NOT NULL,
    prop            TEXT,
    tags            TEXT[] NOT NULL DEFAULT '{}',
    raw_json        JSONB NOT NULL,
    embedding       vector(1024) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pose_filter
    ON pose_templates (valid, count, support, prop, shot);
CREATE INDEX IF NOT EXISTS idx_pose_category
    ON pose_templates (category, count);
CREATE INDEX IF NOT EXISTS idx_pose_tags
    ON pose_templates USING GIN (tags);
"""


def resolve_pose_image(json_path: Path, data: dict) -> Path | None:
    images_dir = json_path.parent.parent / "images"
    if not images_dir.is_dir():
        return None

    declared = data.get("filename")
    if declared:
        candidate = images_dir / declared
        if candidate.is_file():
            return candidate

    stem = json_path.stem
    for ext in IMAGE_EXTS:
        candidate = images_dir / f"{stem}{ext}"
        if candidate.is_file():
            return candidate
    return None


def validate_record(data: dict) -> str | None:
    for field in REQUIRED_FIELDS:
        val = data.get(field)
        if val is None or (isinstance(val, str) and not val.strip()):
            return f"Missing or empty required field '{field}'"

    if not isinstance(data["count"], int) or isinstance(data["count"], bool):
        return f"Invalid 'count' type: {type(data['count']).__name__}"

    tags = data.get("tags")
    if tags is not None and not isinstance(tags, list):
        return "Field 'tags' must be a list"

    return None


def discover_dataset(dataset_root: Path) -> tuple[list[dict], list[str]]:
    records = []
    warnings = []
    seen_paths = set()

    for json_path in sorted(dataset_root.glob("*/*/json/*.json")):
        category = json_path.parents[2].name
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            warnings.append(f"[Bad JSON] {json_path}: {exc}")
            continue

        if not data.get("valid"):
            continue

        err = validate_record(data)
        if err:
            warnings.append(f"[Invalid Schema] {json_path}: {err}")
            continue

        img_path = resolve_pose_image(json_path, data)
        if not img_path:
            warnings.append(f"[Missing Image] No matching image for {json_path}")
            continue

        rel_image_path = img_path.relative_to(dataset_root).as_posix()
        if rel_image_path in seen_paths:
            warnings.append(f"[Duplicate Image] {rel_image_path} referenced again by {json_path}")
            continue
        seen_paths.add(rel_image_path)

        records.append(
            {
                "rel_image_path": rel_image_path,
                "filename": img_path.name,
                "category": category,
                "image_path": str(img_path),
                "json_path": str(json_path),
                "data": data,
            }
        )

    return records, warnings


def build_embedding_text(data: dict, category: str) -> str:
    clean_poses = [re.sub(r"\{subject_\d+\}\s*", "", p) for p in data.get("poses", [])]
    clean_group = re.sub(r"\{subject_\d+\}\s*", "", data.get("group_prompt") or "")
    tags = ", ".join(str(t) for t in (data.get("tags") or []))
    return (
        f"Category: {category}. Shot: {data['shot']}. Angle: {data['angle']}. "
        f"Support: {data['support']}. Tags: {tags}. {clean_group} {' '.join(clean_poses)}"
    ).strip()


async def get_embeddings(client: httpx.AsyncClient, texts: list[str]) -> list[list[float]]:
    res = await client.post(
        f"{ROUTER_URL}/v1/embeddings",
        json={"model": EMBED_MODEL, "input": texts},
        timeout=120.0,
    )
    res.raise_for_status()
    items = sorted(res.json()["data"], key=lambda x: x["index"])
    return [item["embedding"] for item in items]


async def ingest_dataset(dataset_root: Path = DATASET_DIR, batch_size: int = 32):
    records, warnings = discover_dataset(dataset_root)
    print(f"[Scan] Found {len(records)} valid unique image+JSON pairs in {dataset_root}")
    for w in warnings[:20]:
        print(" ", w)

    conn = await psycopg.AsyncConnection.connect(DB_DSN)
    await register_vector_async(conn)
    try:
        async with conn.cursor() as cur:
            await cur.execute(DDL_SQL)
        await conn.commit()

        # Lọc bỏ các record không có thay đổi trong raw_json để tránh re-embed lãng phí
        if not FORCE_REEMBED:
            async with conn.cursor() as cur:
                await cur.execute("SELECT rel_image_path, raw_json FROM pose_templates;")
                existing = {row[0]: row[1] for row in await cur.fetchall()}

            to_ingest = [
                r for r in records
                if r["rel_image_path"] not in existing or existing[r["rel_image_path"]] != r["data"]
            ]
            print(f"[Diff] Skipping {len(records) - len(to_ingest)} unchanged records; {len(to_ingest)} to upsert.")
        else:
            to_ingest = records

        if not to_ingest:
            print("[Done] Everything is up to date.")
            return

        async with httpx.AsyncClient() as client:
            for i in range(0, len(to_ingest), batch_size):
                batch = to_ingest[i : i + batch_size]
                texts = [build_embedding_text(r["data"], r["category"]) for r in batch]
                vectors = await get_embeddings(client, texts)

                async with conn.cursor() as cur:
                    for rec, vec in zip(batch, vectors):
                        d = rec["data"]
                        tags = [str(t) for t in (d.get("tags") or [])]
                        await cur.execute(
                            """
                            INSERT INTO pose_templates (
                                rel_image_path, filename, category, image_path,
                                valid, count, shot, angle, support, prop,
                                tags, raw_json, embedding
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                            ON CONFLICT (rel_image_path) DO UPDATE SET
                                filename   = EXCLUDED.filename,
                                category   = EXCLUDED.category,
                                image_path = EXCLUDED.image_path,
                                valid      = EXCLUDED.valid,
                                count      = EXCLUDED.count,
                                shot       = EXCLUDED.shot,
                                angle      = EXCLUDED.angle,
                                support    = EXCLUDED.support,
                                prop       = EXCLUDED.prop,
                                tags       = EXCLUDED.tags,
                                raw_json   = EXCLUDED.raw_json,
                                embedding  = EXCLUDED.embedding
                            WHERE pose_templates.raw_json IS DISTINCT FROM EXCLUDED.raw_json
                               OR pose_templates.category IS DISTINCT FROM EXCLUDED.category;
                            """,
                            (
                                rec["rel_image_path"],
                                rec["filename"],
                                rec["category"],
                                rec["image_path"],
                                bool(d["valid"]),
                                d["count"],
                                d["shot"],
                                d["angle"],
                                d["support"],
                                d.get("prop"),
                                tags,
                                json.dumps(d),
                                Vector(vec),
                            ),
                        )
                await conn.commit()
                print(f"[Ingested] {min(i + batch_size, len(to_ingest))}/{len(to_ingest)}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(ingest_dataset())