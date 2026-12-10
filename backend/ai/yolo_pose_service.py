"""CPU-only YOLO11n-pose skeleton extraction and stick-figure comparison helpers."""
from __future__ import annotations

import base64
import io
import math
import threading
from typing import Any

from PIL import Image, ImageDraw, UnidentifiedImageError

KEYPOINT_NAMES = (
    "nose",
    "left_eye",
    "right_eye",
    "left_ear",
    "right_ear",
    "left_shoulder",
    "right_shoulder",
    "left_elbow",
    "right_elbow",
    "left_wrist",
    "right_wrist",
    "left_hip",
    "right_hip",
    "left_knee",
    "right_knee",
    "left_ankle",
    "right_ankle",
)

BONE_GROUPS: dict[str, list[tuple[int, int]]] = {
    "head_torso": [
        (0, 1),
        (0, 2),
        (1, 3),
        (2, 4),
        (5, 6),
        (5, 11),
        (6, 12),
        (11, 12),
    ],
    "left_arm": [(5, 7), (7, 9)],
    "right_arm": [(6, 8), (8, 10)],
    "left_leg": [(11, 13), (13, 15)],
    "right_leg": [(12, 14), (14, 16)],
}

ALL_BONES: list[tuple[int, int, str]] = [
    (a, b, group)
    for group, edges in BONE_GROUPS.items()
    for a, b in edges
]

GROUP_COLORS: dict[str, tuple[int, int, int]] = {
    "head_torso": (56, 189, 248),  # cyan
    "left_arm": (59, 130, 246),    # blue
    "right_arm": (249, 115, 22),   # orange
    "left_leg": (168, 85, 247),    # purple
    "right_leg": (234, 179, 8),    # yellow
}

MIN_KP_CONF = 0.25

_yolo_lock = threading.Lock()
_yolo_models: dict[str, Any] = {}


def _get_yolo_model(model_name: str = "yolo11n-pose.pt") -> Any:
    cached = _yolo_models.get(model_name)
    if cached is not None:
        return cached
    with _yolo_lock:
        cached = _yolo_models.get(model_name)
        if cached is not None:
            return cached
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise RuntimeError(
                "ultralytics package is not installed; install backend/ai/requirements.txt to enable YOLO pose."
            ) from exc
        model = YOLO(model_name)
        _yolo_models[model_name] = model
        return model


def _angle_deg(a: list[float], b: list[float], c: list[float]) -> float | None:
    """Computes interior angle (0-180 deg) at joint b formed by segments b->a and b->c."""
    if min(a[2], b[2], c[2]) < MIN_KP_CONF:
        return None
    v1x, v1y = a[0] - b[0], a[1] - b[1]
    v2x, v2y = c[0] - b[0], c[1] - b[1]
    n1 = math.hypot(v1x, v1y)
    n2 = math.hypot(v2x, v2y)
    if n1 < 1e-5 or n2 < 1e-5:
        return None
    cos_val = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (n1 * n2)))
    return round(math.degrees(math.acos(cos_val)), 1)


def _segment_tilt_deg(a: list[float], b: list[float]) -> float | None:
    """Computes angle (-180..180 deg) of vector a->b relative to horizontal axis."""
    if min(a[2], b[2]) < MIN_KP_CONF:
        return None
    dx, dy = b[0] - a[0], b[1] - a[1]
    if math.hypot(dx, dy) < 1e-5:
        return None
    return round(math.degrees(math.atan2(dy, dx)), 1)


def compute_pose_angles(keypoints: list[list[float]]) -> dict[str, float | None]:
    """Extracts geometric joint angles from normalized 17x3 COCO keypoints."""
    if len(keypoints) < 17:
        return {}
    return {
        "torso_tilt": _segment_tilt_deg(
            [
                (keypoints[5][0] + keypoints[6][0]) / 2,
                (keypoints[5][1] + keypoints[6][1]) / 2,
                min(keypoints[5][2], keypoints[6][2]),
            ],
            [
                (keypoints[11][0] + keypoints[12][0]) / 2,
                (keypoints[11][1] + keypoints[12][1]) / 2,
                min(keypoints[11][2], keypoints[12][2]),
            ],
        ),
        "shoulder_tilt": _segment_tilt_deg(keypoints[5], keypoints[6]),
        "left_shoulder": _angle_deg(keypoints[11], keypoints[5], keypoints[7]),
        "left_elbow": _angle_deg(keypoints[5], keypoints[7], keypoints[9]),
        "right_shoulder": _angle_deg(keypoints[12], keypoints[6], keypoints[8]),
        "right_elbow": _angle_deg(keypoints[6], keypoints[8], keypoints[10]),
        "left_hip": _angle_deg(keypoints[5], keypoints[11], keypoints[13]),
        "left_knee": _angle_deg(keypoints[11], keypoints[13], keypoints[15]),
        "right_hip": _angle_deg(keypoints[6], keypoints[12], keypoints[14]),
        "right_knee": _angle_deg(keypoints[12], keypoints[14], keypoints[16]),
    }


def _center_x(keypoints: list[list[float]]) -> float:
    visible = [kp[0] for kp in keypoints if kp[2] >= MIN_KP_CONF]
    if visible:
        return sum(visible) / len(visible)
    return sum(kp[0] for kp in keypoints) / max(1, len(keypoints))


def extract_skeleton_from_bytes(
    img_bytes: bytes,
    *,
    model_name: str = "yolo11n-pose.pt",
    device: str = "cpu",
    max_people: int = 4,
    conf: float = 0.25,
) -> dict[str, Any]:
    """Runs YOLO11n-pose on CPU and returns normalized 17-keypoint skeletons."""
    try:
        with Image.open(io.BytesIO(img_bytes)) as img:
            rgb = img.convert("RGB")
            width, height = rgb.size
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError(f"Invalid image bytes: {exc}") from exc

    model = _get_yolo_model(model_name)
    results = model.predict(
        source=rgb,
        device=device,
        conf=conf,
        verbose=False,
    )
    persons: list[dict[str, Any]] = []
    raw_person_count = 0
    if results:
        res0 = results[0]
        kps_obj = getattr(res0, "keypoints", None)
        boxes_obj = getattr(res0, "boxes", None)
        if kps_obj is not None and getattr(kps_obj, "xy", None) is not None:
            xy_list = kps_obj.xy.cpu().tolist()
            conf_list = (
                kps_obj.conf.cpu().tolist()
                if getattr(kps_obj, "conf", None) is not None
                else [[1.0] * len(pts) for pts in xy_list]
            )
            box_xyxy = (
                boxes_obj.xyxy.cpu().tolist()
                if boxes_obj is not None and getattr(boxes_obj, "xyxy", None) is not None
                else []
            )
            box_confs = (
                boxes_obj.conf.cpu().tolist()
                if boxes_obj is not None and getattr(boxes_obj, "conf", None) is not None
                else [1.0] * len(xy_list)
            )
            raw_entries = []
            for idx, pts in enumerate(xy_list):
                confs = conf_list[idx] if idx < len(conf_list) else [1.0] * len(pts)
                norm_kps = [
                    [
                        round(float(x) / max(1, width), 4),
                        round(float(y) / max(1, height), 4),
                        round(float(c), 3),
                    ]
                    for (x, y), c in zip(pts, confs)
                ]
                area = 0.0
                if idx < len(box_xyxy):
                    x1, y1, x2, y2 = box_xyxy[idx]
                    area = max(0.0, (x2 - x1) * (y2 - y1))
                score = float(box_confs[idx]) if idx < len(box_confs) else 1.0
                raw_entries.append({
                    "area": area,
                    "score": score,
                    "keypoints": norm_kps,
                })

            raw_person_count = len(raw_entries)
            raw_entries.sort(key=lambda e: e["area"] * e["score"], reverse=True)
            selected = raw_entries[: max(1, min(4, int(max_people or 4)))]
            selected.sort(key=lambda e: _center_x(e["keypoints"]))

            for entry in selected:
                kps = entry["keypoints"]
                persons.append({
                    "confidence": round(entry["score"], 3),
                    "center_x": round(_center_x(kps), 4),
                    "keypoints": kps,
                    "angles": compute_pose_angles(kps),
                })

    return {
        "image_width": width,
        "image_height": height,
        "person_count": len(persons),
        "raw_person_count": raw_person_count,
        "persons": persons,
        "bones": [
            {"from": a, "to": b, "id": f"{a}-{b}", "group": grp}
            for a, b, grp in ALL_BONES
        ],
    }


def _draw_normalized_persons(persons: list[dict[str, Any]], size: int = 256) -> str:
    """Renders detected persons as a clean color-coded stick figure JPEG base64."""
    canvas = Image.new("RGB", (size, size), (18, 16, 22))
    draw = ImageDraw.Draw(canvas)

    all_pts = [
        (kp[0], kp[1])
        for p in persons
        for kp in (p.get("keypoints") or [])
        if len(kp) >= 3 and kp[2] >= MIN_KP_CONF
    ]
    if not all_pts:
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=88)
        return base64.b64encode(buf.getvalue()).decode()

    xs = [pt[0] for pt in all_pts]
    ys = [pt[1] for pt in all_pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span = max(max_x - min_x, max_y - min_y, 0.15)
    pad = size * 0.12
    usable = size - 2 * pad
    cx = (min_x + max_x) / 2.0
    cy = (min_y + max_y) / 2.0

    def to_px(kp: list[float]) -> tuple[float, float]:
        nx = ((kp[0] - cx) / span) * usable + size / 2.0
        ny = ((kp[1] - cy) / span) * usable + size / 2.0
        return nx, ny

    for person in persons:
        kps = person.get("keypoints") or []
        if len(kps) < 17:
            continue
        for a, b, grp in ALL_BONES:
            if kps[a][2] >= MIN_KP_CONF and kps[b][2] >= MIN_KP_CONF:
                p1 = to_px(kps[a])
                p2 = to_px(kps[b])
                draw.line([p1, p2], fill=GROUP_COLORS[grp], width=4)
        for kp in kps:
            if kp[2] >= MIN_KP_CONF:
                px, py = to_px(kp)
                draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=(255, 255, 255))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


def _angle_diff_deg(a: float, b: float, *, periodic: bool = False) -> float:
    diff = abs(float(a) - float(b))
    if periodic:
        diff = diff % 360.0
        return round(min(diff, 360.0 - diff), 1)
    return round(diff, 1)


def match_live_to_reference_persons(
    ref_persons: list[dict[str, Any]],
    live_persons: list[dict[str, Any]],
) -> list[tuple[int, int]]:
    """Greedily matches live detected persons to reference slots by horizontal position."""
    if not ref_persons or not live_persons:
        return []
    pairs: list[tuple[float, int, int]] = []
    for r_idx, rp in enumerate(ref_persons):
        rx = rp.get("center_x")
        if rx is None:
            rx = _center_x(rp.get("keypoints") or [])
        for l_idx, lp in enumerate(live_persons):
            lx = lp.get("center_x")
            if lx is None:
                lx = _center_x(lp.get("keypoints") or [])
            pairs.append((abs(float(rx) - float(lx)), r_idx, l_idx))
    pairs.sort(key=lambda item: item[0])

    used_ref: set[int] = set()
    used_live: set[int] = set()
    matched: list[tuple[int, int]] = []
    for _, r_idx, l_idx in pairs:
        if r_idx in used_ref or l_idx in used_live:
            continue
        used_ref.add(r_idx)
        used_live.add(l_idx)
        matched.append((r_idx, l_idx))
    matched.sort(key=lambda item: item[0])
    return matched


_GROUP_ANGLE_KEYS: dict[str, tuple[tuple[str, bool], ...]] = {
    "head_torso": (("torso_tilt", True), ("shoulder_tilt", True)),
    "left_arm": (("left_shoulder", False), ("left_elbow", False)),
    "right_arm": (("right_shoulder", False), ("right_elbow", False)),
    "left_leg": (("left_hip", False), ("left_knee", False)),
    "right_leg": (("right_hip", False), ("right_knee", False)),
}


def evaluate_group_angle_deltas(
    ref_person: dict[str, Any],
    live_person: dict[str, Any],
) -> dict[str, float | None]:
    """Computes max absolute angle delta (deg) per bone group for tolerant pose matching."""
    ra = ref_person.get("angles") or compute_pose_angles(ref_person.get("keypoints") or [])
    la = live_person.get("angles") or compute_pose_angles(live_person.get("keypoints") or [])
    deltas: dict[str, float | None] = {}
    for grp, specs in _GROUP_ANGLE_KEYS.items():
        grp_diffs = []
        for key, periodic in specs:
            rv = ra.get(key)
            lv = la.get(key)
            if rv is not None and lv is not None:
                grp_diffs.append(_angle_diff_deg(rv, lv, periodic=periodic))
        deltas[grp] = max(grp_diffs) if grp_diffs else None
    return deltas


def summarize_skeleton_comparison(
    ref_skeleton: dict[str, Any],
    live_skeleton: dict[str, Any],
    matched_pairs: list[tuple[int, int]] | None = None,
) -> tuple[str, str, str]:
    """Produces (ref_img_b64, live_img_b64, geometric_summary_text) for System-1."""
    ref_persons = ref_skeleton.get("persons") or []
    live_persons = live_skeleton.get("persons") or []
    if matched_pairs is None:
        matched_pairs = match_live_to_reference_persons(ref_persons, live_persons)

    ref_b64 = _draw_normalized_persons(ref_persons)
    live_b64 = _draw_normalized_persons(live_persons)

    lines = [
        f"Reference person_count={len(ref_persons)}, Live person_count={len(live_persons)}.",
        "Color legend in both stick-figure images: cyan=head/torso, blue=left_arm, orange=right_arm, purple=left_leg, yellow=right_leg.",
    ]
    for r_idx, l_idx in matched_pairs:
        ra = ref_persons[r_idx].get("angles") or compute_pose_angles(ref_persons[r_idx].get("keypoints") or [])
        la = live_persons[l_idx].get("angles") or compute_pose_angles(live_persons[l_idx].get("keypoints") or [])
        diffs = []
        for k, periodic in (
            ("torso_tilt", True),
            ("shoulder_tilt", True),
            ("left_shoulder", False),
            ("left_elbow", False),
            ("right_shoulder", False),
            ("right_elbow", False),
            ("left_hip", False),
            ("left_knee", False),
            ("right_hip", False),
            ("right_knee", False),
        ):
            rv = ra.get(k)
            lv = la.get(k)
            if rv is not None and lv is not None:
                delta = _angle_diff_deg(rv, lv, periodic=periodic)
                diffs.append(f"{k}: ref={rv}deg vs live={lv}deg (diff={delta}deg)")
        if diffs:
            lines.append(f"Matched pair ref#{r_idx + 1} <-> live#{l_idx + 1} angles: " + "; ".join(diffs))

    return ref_b64, live_b64, "\n".join(lines)


def visible_bone_groups_for_person(person: dict[str, Any]) -> dict[str, bool]:
    """Reports which bone groups have visible keypoints for a single person."""
    visibility = {grp: False for grp in BONE_GROUPS}
    kps = person.get("keypoints") or []
    if len(kps) < 17:
        return visibility
    for grp, edges in BONE_GROUPS.items():
        if any(kps[a][2] >= MIN_KP_CONF and kps[b][2] >= MIN_KP_CONF for a, b in edges):
            visibility[grp] = True
    return visibility


def visible_bone_groups(skeleton: dict[str, Any]) -> dict[str, bool]:
    """Reports which bone groups have visible keypoints in a skeleton."""
    persons = skeleton.get("persons") or []
    visibility = {grp: False for grp in BONE_GROUPS}
    for person in persons:
        p_vis = visible_bone_groups_for_person(person)
        for grp, flag in p_vis.items():
            if flag:
                visibility[grp] = True
    return visibility


def map_group_status_to_bones(group_status: dict[str, bool]) -> dict[str, bool]:
    """Expands 5 group verdicts into per-bone verdicts keyed by 'from-to'."""
    bone_status: dict[str, bool] = {}
    for a, b, grp in ALL_BONES:
        bone_status[f"{a}-{b}"] = bool(group_status.get(grp, False))
    return bone_status


def compute_yolo_pose_score(
    ref_skeleton: dict[str, Any],
    cap_skeleton: dict[str, Any],
    *,
    tolerance_deg: float = 15.0,
) -> tuple[float | None, dict[str, Any]]:
    """Computes a smooth 0-100 geometric pose similarity score between two skeletons."""
    ref_persons = ref_skeleton.get("persons") or []
    cap_persons = cap_skeleton.get("persons") or []
    if not ref_persons:
        return None, {"reason": "no_reference_person"}
    if not cap_persons:
        return 0.0, {
            "reason": "no_captured_person",
            "ref_count": len(ref_persons),
            "cap_count": 0,
        }

    matched_pairs = match_live_to_reference_persons(ref_persons, cap_persons)
    matched_by_ref = {r_idx: l_idx for r_idx, l_idx in matched_pairs}
    max_falloff = max(15.0, 75.0 - float(tolerance_deg))

    all_scores: list[float] = []
    per_person: list[dict[str, Any]] = []

    for r_idx, ref_person in enumerate(ref_persons):
        ref_vis = visible_bone_groups_for_person(ref_person)
        visible_groups = [grp for grp, is_vis in ref_vis.items() if is_vis]
        l_idx = matched_by_ref.get(r_idx)
        person_groups: dict[str, dict[str, Any]] = {}

        if l_idx is None:
            for grp in visible_groups:
                all_scores.append(0.0)
                person_groups[grp] = {"score": 0.0, "delta_deg": None, "matched": False}
            per_person.append({"ref_index": r_idx, "cap_index": None, "groups": person_groups})
            continue

        cap_person = cap_persons[l_idx]
        cap_vis = visible_bone_groups_for_person(cap_person)
        deltas = evaluate_group_angle_deltas(ref_person, cap_person)

        for grp in visible_groups:
            if not cap_vis.get(grp, False):
                score = 0.0
                delta = None
            else:
                delta = deltas.get(grp)
                if delta is None:
                    # Fallback whenkeypoints are visible but a 3-point angle lacks one joint.
                    score = 70.0
                elif float(delta) <= float(tolerance_deg):
                    score = 100.0
                else:
                    excess = float(delta) - float(tolerance_deg)
                    score = round(max(0.0, 100.0 * (1.0 - excess / max_falloff)), 1)
            all_scores.append(score)
            person_groups[grp] = {
                "score": score,
                "delta_deg": delta,
                "matched": True,
            }

        per_person.append({"ref_index": r_idx, "cap_index": l_idx, "groups": person_groups})

    if not all_scores:
        return None, {"reason": "no_visible_reference_groups"}

    final_score = round(sum(all_scores) / len(all_scores), 1)
    return final_score, {
        "ref_count": len(ref_persons),
        "cap_count": len(cap_persons),
        "matched_pairs": len(matched_pairs),
        "tolerance_deg": float(tolerance_deg),
        "per_person": per_person,
    }
