"""Stand-alone Stage-0/3 regression tests using only Pillow/FastAPI/httpx already in environment.
Loads selected Python functions through AST so PostgreSQL packages/server are not needed.
Run: python3 tests/test_v17_ai.py
"""
import ast
import asyncio
import base64
import io
import json
import random
import re
import uuid
from pathlib import Path
from types import SimpleNamespace
import time
import httpx
from fastapi import HTTPException
from PIL import Image
from pydantic import BaseModel

SOURCE = Path(__file__).resolve().parents[1] / 'backend/ai/pose_pipeline_plugin.py'
TREE = ast.parse(SOURCE.read_text(encoding='utf-8'))
WANTED = {
    'normalize_to_jpeg_bytes', '_prepare_similarity_images', '_prepare_vlm_images', '_is_context_overflow',
    '_extract_expected_score', '_extract_expected_pct', '_choice_matches',
    '_bind_subject_tokens', '_strip_pose_location_bias', 'build_qwen_prompt',
    '_prepare_stage2_images', 'compute_target_size',
    '_count_preview_people', '_expected_subject_count', '_request_stage2_edit', 'run_stage2_preview',
    '_build_anchored_rag_query', 'retrieve_ranked_poses',
    'ensure_benchmark_table', '_timings_sec_to_ms', 'record_ai_benchmark',
    '_run_benchmarked_stage', 'get_benchmarks_endpoint',
    'validate_upload_endpoint', '_parse_coaching_json', 'generate_similarity_coaching_vlm',
    '_compute_hybrid_yolo_similarity', 'evaluate_capture_similarity',
    'SimilarityBreakdown', 'CaptureSimilarityResponse', 'ImageValidationResponse',
    'Stage2PreviewResponse',
    'PoseSkeletonResponse', 'SkeletonValidateResponse',
    'evaluate_skeleton_alignment',
    '_raise_with_detail', 'preload_llama_model', 'ensure_model_ready',
}
NODES = []
for item in TREE.body:
    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and item.name in WANTED:
        item.decorator_list = []
        NODES.append(item)
import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.ai.yolo_pose_service import (
    BONE_GROUPS,
    compute_pose_angles,
    compute_yolo_pose_score,
    evaluate_group_angle_deltas,
    extract_skeleton_from_bytes,
    map_group_status_to_bones,
    match_live_to_reference_persons,
    summarize_skeleton_comparison,
    visible_bone_groups,
    visible_bone_groups_for_person,
)

context = {
    'asyncio': asyncio, 'base64': base64, 'io': io, 'json': json, 'random': random, 're': re, 'uuid': uuid,
    'Image': Image,
    'UnidentifiedImageError': __import__('PIL').UnidentifiedImageError,
    'HTTPException': HTTPException, 'File': lambda x: None, 'Form': lambda x: None,
    'BaseModel': BaseModel, 'Any': __import__('typing').Any,
    'Vector': lambda v: v,
    'BONE_GROUPS': BONE_GROUPS,
    'compute_yolo_pose_score': compute_yolo_pose_score,
    'evaluate_group_angle_deltas': evaluate_group_angle_deltas,
    'extract_skeleton_from_bytes': extract_skeleton_from_bytes,
    'map_group_status_to_bones': map_group_status_to_bones,
    'match_live_to_reference_persons': match_live_to_reference_persons,
    'summarize_skeleton_comparison': summarize_skeleton_comparison,
    'visible_bone_groups': visible_bone_groups,
    'visible_bone_groups_for_person': visible_bone_groups_for_person,
    'DB_SUPPORTS': {'lying', 'seated', 'leaning', 'airborne', 'ground'},
    'SUPPORT_ALIASES': {'sofa': 'seated', 'couch': 'seated', 'chair': 'seated'},
    'AI_BENCHMARKS_DDL': 'CREATE TABLE IF NOT EXISTS ai_benchmarks (...);',
    '_benchmark_table_ready': False,
    '_benchmark_table_lock': asyncio.Lock(),
    'time': time, 'httpx': httpx,
    '_model_readiness_locks': {}, '_model_readiness_state': {},
    'config': SimpleNamespace(
        router_url='http://mock-router',
        sys1_model='d1-2b',
        embed_model='bge-m3',
        rerank_model='bge-reranker-v2-m3',
        default_top_k=6,
        enable_live_benchmarks=False,
        rag_max_cosine_distance=0.65,
        rerank_min_score=0.15,
        upload_usability_min_score=1.5,
        upload_validate_max_edge=512,
        sys1_choice_min_prob=0.60,
        similarity_max_edge=512,
        similarity_retry_edge=256,
        similarity_pass_threshold=70.0,
        similarity_pose_min_threshold=70.0,
        similarity_person_min_prob=0.65,
        similarity_count_min_prob=0.50,
        vlm_model='qwen-3.5-9b-vision',
        router_admin_token='router-secret',
        yolo_pose_model='yolo11n-pose.pt',
        yolo_pose_device='cpu',
        skeleton_validate_model='d1-2b',
        skeleton_choice_min_prob=0.45,
        skeleton_angle_tolerance_deg=15.0,
    ),
}
exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)] + NODES, type_ignores=[])), str(SOURCE), 'exec'), context)
context['CaptureSimilarityResponse'].model_rebuild(_types_namespace=context)
context['SkeletonValidateResponse'].model_rebuild(_types_namespace=context)
REAL_RAISE_WITH_DETAIL = context['_raise_with_detail']
REAL_ENSURE_MODEL_READY = context['ensure_model_ready']


def make_image(width=1280, height=960):
    img = Image.new('RGB', (width, height), (180, 130, 220))
    buff = io.BytesIO(); img.save(buff, 'PNG'); return buff.getvalue()


def expected_quantization(quality):
    output = io.BytesIO()
    Image.new('RGB', (8, 8)).save(output, format='JPEG', quality=quality)
    with Image.open(io.BytesIO(output.getvalue())) as image:
        return image.quantization


def check_image_sizes(payload, limit, quality):
    image_urls = list(payload.get('images', []))
    state_obj = payload.get('state')
    entries = state_obj.get('messages', []) if isinstance(state_obj, dict) else (state_obj if isinstance(state_obj, list) else [])
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        content = entry.get('content', [entry])
        image_urls.extend(
            item['image_url']['url']
            for item in content
            if isinstance(item, dict) and item.get('type') == 'image_url'
        )
    quantization = expected_quantization(quality)
    for image_url in image_urls:
        encoded = image_url.split(',', 1)[1]
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
            assert max(image.size) <= limit, f'Not resized under {limit}: {image.size}'
            assert image.format == 'JPEG'
            assert image.quantization == quantization, f'JPEG quality differs from {quality}'


class FakeUpload:
    async def read(self): return make_image()


class Response:
    def __init__(self, status_code, data, headers=None):
        self.status_code = status_code
        self._data = data
        self.headers = headers or {}
        self.is_error = status_code >= 400
        self.is_success = 200 <= status_code < 300
        self.text = json.dumps(data)
        self.request = SimpleNamespace(url='http://mock-router/v1/systemone')
    def json(self): return self._data


async def test_validation():
    class Client:
        def __init__(self, answers): self.answers = answers; self.calls = []
        async def post(self, url, json, timeout):
            self.calls.append(json)
            check_image_sizes(json, 512, 85)
            return Response(200, {'answers': self.answers})
    answers = dict(valid={'choice': 'yes'}, usability={'score': 2.4},
                   people_count_match={'choice': 'yes'}, full_body_visible={'choice': 'yes'})
    client = Client(answers)
    context['get_http_client'] = lambda: client
    async def ready(client, model_name): return 0
    context['ensure_model_ready'] = ready
    context['_raise_with_detail'] = lambda res, where: None
    check = context['validate_upload_endpoint']
    ok = await check(image=FakeUpload(), kind='group', people_count=4)
    assert ok.valid and ok.usability_score == 2.4
    assert client.calls[-1]['state'] == ''
    assert len(client.calls[-1]['images']) == 1
    assert client.calls[-1]['images'][0].startswith('data:image/jpeg;base64,')
    assert 'people_count_match' in client.calls[-1]['questions']
    assert 'full_body_visible' in client.calls[-1]['questions']
    # Usability below 1.5 (e.g. poor visibility = 1.2) must be rejected
    answers['usability'] = {'score': 1.2}
    assert not (await check(image=FakeUpload(), kind='group', people_count=4)).valid
    answers['usability'] = {'score': 2.4}
    # Low-confidence choice must be rejected
    answers['people_count_match'] = {'choice': 'yes', 'probabilities': {'yes': 0.52, 'no': 0.48}}
    assert not (await check(image=FakeUpload(), kind='group', people_count=4)).valid
    answers['people_count_match'] = {'choice': 'no'}
    assert not (await check(image=FakeUpload(), kind='group', people_count=4)).valid
    answers['people_count_match'] = {'choice': 'yes'}
    answers.pop('full_body_visible')
    assert not (await check(image=FakeUpload(), kind='group', people_count=4)).valid
    answers.pop('people_count_match')
    assert not (await check(image=FakeUpload(), kind='group', people_count=4)).valid
    answers['has_people'] = {'choice': 'yes'}
    assert not (await check(image=FakeUpload(), kind='background', people_count=None)).valid
    answers['has_people'] = {'choice': 'no', 'probabilities': {'yes': 0.45, 'no': 0.55}}
    assert not (await check(image=FakeUpload(), kind='background', people_count=None)).valid
    answers['has_people'] = {'choice': 'no', 'probabilities': {'yes': 0.05, 'no': 0.95}}
    assert (await check(image=FakeUpload(), kind='background', people_count=None)).valid
    try: await check(image=FakeUpload(), kind='group', people_count=None)
    except HTTPException as e: assert e.status_code == 422
    else: raise AssertionError('Missing people_count was not rejected')
    print('PASS Stage-0: actual AI requests, people/full-body/prob checks, fail-closed, 512px q85')


async def test_similarity_retry_and_model_readiness():
    event = asyncio.Event()
    ready_models = []
    orig_hybrid = context['_compute_hybrid_yolo_similarity']
    context['_compute_hybrid_yolo_similarity'] = lambda p, c, e: (None, {'reason': 'yolo_unavailable'})
    class Client:
        def __init__(self): self.calls=[]
        async def post(self, url, json, timeout):
            self.calls.append((url, json))
            if url.endswith('/v1/chat/completions'):
                assert json['model'] == context['config'].vlm_model
                return Response(200, {
                    'choices': [{
                        'message': {
                            'content': '{"title": "Gợi ý điều chỉnh từ VLM", "tips": ["Nâng khuỷu tay trái lên ngang vai.", "Bước chân phải lên trước một nửa bàn chân."]}'
                        }
                    }]
                })
            # System-1 similarity must ask ONLY pure-pose + person gates
            q_keys = set(json['questions'].keys())
            assert q_keys == {'has_person_in_captured', 'subject_count_match', 'pose_alignment', 'pose_details'}, q_keys
            if len(self.calls) == 1:
                check_image_sizes(json, 512, 85)
                return Response(422, {'error': 'input (42028 tokens) is too large to process; increase physical batch size'})
            check_image_sizes(json, 256, 85)
            answers = {
                'has_person_in_captured': {'choice': 'yes', 'probabilities': {'yes': 0.95, 'no': 0.05}},
                'subject_count_match': {'choice': 'yes', 'probabilities': {'yes': 0.92, 'no': 0.08}},
                'pose_alignment': {'score': 2.8},
                'pose_details': {'score': 2.8},
            }
            return Response(200, {'answers': answers})
    client = Client()
    context['get_http_client'] = lambda: client
    async def ready(client, model_name):
        ready_models.append(model_name)
        if len(ready_models) == 1:
            assert model_name == 'd1-2b'
            await event.wait()
        return 0.01
    context['ensure_model_ready'] = ready
    def raise_with_detail(res, where):
        if res.is_error: raise HTTPException(status_code=502, detail=res.text)
    context['_raise_with_detail'] = raise_with_detail
    try:
        task=asyncio.create_task(context['evaluate_capture_similarity'](make_image(), make_image()))
        await asyncio.sleep(0.03)
        assert len(client.calls) == 0, 'Similarity started before model preload completed'
        event.set()
        result=await task
        assert len(client.calls) == 3
        assert ready_models == ['d1-2b', context['config'].vlm_model]
        assert result.timings_sec['retried_at_smaller_size'] == 1.0
        assert result.timings_sec['image_edge_used'] == 256.0
        assert result.passed is True
        assert result.threshold == 70.0
        assert result.coaching_title == 'Gợi ý điều chỉnh từ VLM'
        assert result.coaching_tips == ['Nâng khuỷu tay trái lên ngang vai.', 'Bước chân phải lên trước một nửa bàn chân.']
        print('PASS Stage-3: pure-pose System-1 questions, 512px->256px retry, and VLM_MODEL coaching')
    finally:
        context['_compute_hybrid_yolo_similarity'] = orig_hybrid


async def test_similarity_gates():
    async def ready(client, model_name):
        return 0.0
    context['ensure_model_ready'] = ready
    context['_raise_with_detail'] = lambda res, where: None
    orig_hybrid = context['_compute_hybrid_yolo_similarity']

    class StaticClient:
        def __init__(self, answers):
            self.answers = answers
            self.last_payload = None
        async def post(self, url, json, timeout):
            if url.endswith('/v1/chat/completions'):
                return Response(200, {'choices': [{'message': {'content': '{"title": "Đề xuất từ VLM", "tips": ["Đặt tay trái lên hông, chân phải bước nhẹ lên trước."]}'}}]})
            self.last_payload = json
            return Response(200, {'answers': self.answers})

    evaluate = context['evaluate_capture_similarity']
    try:
        context['_compute_hybrid_yolo_similarity'] = lambda p, c, e: (None, {'reason': 'yolo_unavailable'})

        # 1. Empty background (no person), even if model gives raw scores
        context['get_http_client'] = lambda: StaticClient({
            'has_person_in_captured': {'choice': 'no', 'probabilities': {'yes': 0.1, 'no': 0.9}},
            'subject_count_match': {'choice': 'no', 'probabilities': {'yes': 0.1, 'no': 0.9}},
            'pose_alignment': {'score': 2.2},
            'pose_details': {'score': 2.2},
        })
        res_empty = await evaluate(make_image(), make_image(), expected_people=1)
        assert res_empty.has_person is False
        assert res_empty.passed is False
        assert res_empty.gate_reason == 'no_person_detected'
        assert res_empty.breakdown.pose_alignment == 0.0
        assert res_empty.similarity_score == 0.0

        # 2. Low-confidence person detection must also fail closed
        context['get_http_client'] = lambda: StaticClient({
            'has_person_in_captured': {'choice': 'yes', 'probabilities': {'yes': 0.55, 'no': 0.45}},
            'subject_count_match': {'choice': 'yes', 'probabilities': {'yes': 0.8, 'no': 0.2}},
            'pose_alignment': {'score': 2.5},
            'pose_details': {'score': 2.5},
        })
        res_uncertain = await evaluate(make_image(), make_image())
        assert res_uncertain.has_person is False
        assert res_uncertain.passed is False
        assert res_uncertain.gate_reason == 'no_person_detected'

        # 3. Wrong person count must cap pose & total score, while >= 0.50 yes passes
        context['get_http_client'] = lambda: StaticClient({
            'has_person_in_captured': {'choice': 'yes', 'probabilities': {'yes': 0.95, 'no': 0.05}},
            'subject_count_match': {'choice': 'yes', 'probabilities': {'yes': 0.55, 'no': 0.45}},
            'pose_alignment': {'score': 2.8},
            'pose_details': {'score': 2.8},
        })
        res_count_ok = await evaluate(make_image(), make_image(), expected_people=2)
        assert res_count_ok.subject_count_match is True
        assert res_count_ok.passed is True

        context['get_http_client'] = lambda: StaticClient({
            'has_person_in_captured': {'choice': 'yes', 'probabilities': {'yes': 0.95, 'no': 0.05}},
            'subject_count_match': {'choice': 'no', 'probabilities': {'yes': 0.2, 'no': 0.8}},
            'pose_alignment': {'score': 2.8},
            'pose_details': {'score': 2.8},
        })
        res_count = await evaluate(make_image(), make_image(), expected_people=2)
        assert res_count.has_person is True
        assert res_count.subject_count_match is False
        assert res_count.passed is False
        assert res_count.gate_reason == 'subject_count_mismatch'
        assert res_count.breakdown.pose_alignment <= 35.0
        assert res_count.similarity_score <= 45.0

        # 4. Hybrid weighting (50% YOLO + 50% System-1 Pure Pose)
        context['_compute_hybrid_yolo_similarity'] = lambda p, c, e: (90.0, {'matched_pairs': 1})
        context['get_http_client'] = lambda: StaticClient({
            'has_person_in_captured': {'choice': 'yes'},
            'subject_count_match': {'choice': 'yes'},
            'pose_alignment': {'score': 2.4},  # 80.0%
            'pose_details': {'score': 2.4},    # 80.0% -> sys1_pose = 80.0%
        })
        res_hybrid = await evaluate(make_image(), make_image(), expected_people=1)
        assert res_hybrid.breakdown.yolo_pose == 90.0
        assert res_hybrid.breakdown.sys1_pose == 80.0
        assert res_hybrid.breakdown.pose_alignment == 85.0
        assert res_hybrid.similarity_score == 85.0
        assert res_hybrid.passed is True

        # 5. Hybrid >= 70% (e.g. YOLO 92%) but sys1_pose < 70% must fail with pose_below_minimum
        context['_compute_hybrid_yolo_similarity'] = lambda p, c, e: (92.0, {'matched_pairs': 1})
        context['get_http_client'] = lambda: StaticClient({
            'has_person_in_captured': {'choice': 'yes'},
            'subject_count_match': {'choice': 'yes'},
            'pose_alignment': {'score': 1.8},  # 60.0%
            'pose_details': {'score': 2.25},   # 75.0% -> sys1_pose = 65.2%
        })
        res_pose_floor = await evaluate(make_image(), make_image())
        assert res_pose_floor.similarity_score == 78.6
        assert res_pose_floor.passed is False
        assert res_pose_floor.gate_reason == 'pose_below_minimum'

        # 6. pose_template mode ignores studio backdrop cleanly
        context['_compute_hybrid_yolo_similarity'] = lambda p, c, e: (None, {'reason': 'yolo_unavailable'})
        context['get_http_client'] = lambda: StaticClient({
            'has_person_in_captured': {'choice': 'yes'},
            'subject_count_match': {'choice': 'yes'},
            'pose_alignment': {'score': 2.7},  # 90.0%
            'pose_details': {'score': 2.4},    # 80.0% -> 0.65*90 + 0.35*80 = 86.5
        })
        res_template = await evaluate(make_image(), make_image(), reference_mode='pose_template')
        assert res_template.reference_mode == 'pose_template'
        assert res_template.similarity_score == 86.5
        assert res_template.passed is True
        print('PASS Stage-3 gates: hybrid 50/50, no_person_detected, subject_count_mismatch, pose_below_minimum, pose_template')
    finally:
        context['_compute_hybrid_yolo_similarity'] = orig_hybrid


def test_build_qwen_prompt():
    build = context['build_qwen_prompt']
    # Airborne support + legs crossed must preserve held prop and use mid-air placement
    p_air = build(
        analysis={
            'bg_desc': 'sunny beach',
            'placement_hint': 'standing on the open sand',
            'subject_descs': ['a woman holding a sunhat'],
        },
        pose_json={
            'support': 'airborne',
            'shot': 'full_body',
            'angle': 'low_angle',
            'poses': ['{subject_1} jumping mid-air with legs crossed'],
        },
    )
    assert 'mid-air' in p_air
    assert 'holding a sunhat' in p_air
    assert 'open sand' not in p_air  # conflicting 'standing' verb removed
    assert p_air.count('a woman holding a sunhat') == 1
    assert 'the subject jumping mid-air' in p_air
    assert 'strictly 1 person total' in p_air
    assert 'do not duplicate the subject' in p_air

    # Ground sitting/kneeling pose must NOT force 'standing naturally'
    p_sit_ground = build(
        analysis={
            'bg_desc': 'stone courtyard at night',
            'placement_hint': '',
            'subject_descs': ['a young man in a black tuxedo'],
        },
        pose_json={
            'support': 'ground',
            'shot': 'full_body',
            'angle': 'eye_level',
            'poses': ['{subject_1} sitting cross-legged on the ground, on the left'],
        },
    )
    assert 'standing naturally' not in p_sit_ground
    assert 'on the left' not in p_sit_ground  # solo pose still strips edge bias
    assert 'strictly 1 person total' in p_sit_ground

    # Ground support + sofa landmark in placement_hint must NOT be stripped, and multi-subject uses Subject N + preserves spatial cues
    p_group = build(
        analysis={
            'bg_desc': 'bright living room',
            'placement_hint': 'standing on the floor next to the sofa',
            'subject_descs': ['a man in white shirt', 'a woman in blue dress'],
        },
        pose_json={
            'support': 'ground',
            'shot': 'full_body',
            'angle': 'eye_level',
            'group_prompt': '{subject_1} on the left and {subject_2} on the right, seated at a table leaning slightly together',
            'poses': [],
        },
    )
    assert 'next to the sofa' in p_group
    assert 'all 2 subjects' in p_group
    assert 'Include all 2 subjects clearly' in p_group
    assert 'Subject 1: a man in white shirt; Subject 2: a woman in blue dress' in p_group
    assert p_group.count('a man in white shirt') == 1
    assert p_group.count('a woman in blue dress') == 1
    assert 'Subject 1 on the left and Subject 2 on the right' in p_group
    assert 'seated at a table' not in p_group
    assert 'strictly 2 people total with no extra people' in p_group
    assert 'without omitting, merging, or duplicating anyone' in p_group
    print('PASS Stage-2 prompt: airborne, hands_occupied precision, placement_hint conflict, multi-subject, anti-duplication')


async def test_model_readiness_is_single_flight():
    class Client:
        def __init__(self): self.models = []; self.load_headers = []
        async def get(self, url, timeout):
            assert url.endswith('/models')
            return Response(200, {'data': [{'id': name} for name in self.models]})
        async def post(self, url, json, headers, timeout):
            assert url.endswith('/v1/models/load')
            await asyncio.sleep(0.02)
            self.models.append(json['model'])
            self.load_headers.append(headers)
            return Response(200, {'status': 'loaded'})
    client = Client()
    context['_model_readiness_locks'].clear()
    context['_model_readiness_state'].clear()
    results = await asyncio.gather(*[
        REAL_ENSURE_MODEL_READY(client, 'd1-omni-2b') for _ in range(4)
    ])
    assert all(wait >= 0 for wait in results)
    assert client.models == ['d1-omni-2b']
    assert client.load_headers == [{'X-Router-Admin-Token': 'router-secret'}]
    assert context['_model_readiness_state']['d1-omni-2b'] == 'ready'

    # Preview generation must not schedule speculative LLM-group warmup afterward.
    src = SOURCE.read_text()
    stage2 = src[src.index('async def run_stage2_preview('):src.index('# STAGE 3:')]
    assert 'schedule_model_warmup' not in stage2
    assert 'rewarm_after' not in stage2
    print('PASS readiness: per-model single-flight load and no post-preview warmup')


async def test_router_busy_is_preserved():
    response = Response(503, {'detail': 'GPU request queue is full; retry later'}, {'retry-after': '2'})
    try:
        REAL_RAISE_WITH_DETAIL(response, 'systemone')
    except HTTPException as error:
        assert error.status_code == 503
        assert error.headers == {'Retry-After': '2'}
        assert error.detail['code'] == 'AI_BUSY'
    else:
        raise AssertionError('Router queue rejection was not propagated')
    print('PASS overload: router busy status, code, and Retry-After are preserved')


async def test_retrieve_ranked_poses_keeps_full_top_k_when_below_threshold():
    # Tier 1 returns 2 rows; Tier 2 returns 4 more; Tier 3 returns 6 more -> total 12 unique poses.
    # Reranker returns ALL relevance_scores < 0.15 -> must STILL return 12 poses sorted by score!
    tier1 = [(f'pose_{i}.jpg', f'/tmp/pose_{i}.jpg', {'support': 'ground', 'poses': [f'p{i}']}, 0.2 + i * 0.05) for i in range(2)]
    tier2 = [(f'pose_{i}.jpg', f'/tmp/pose_{i}.jpg', {'support': 'ground', 'poses': [f'p{i}']}, 0.7 + i * 0.02) for i in range(2, 6)]
    tier3 = [(f'pose_{i}.jpg', f'/tmp/pose_{i}.jpg', {'support': 'seated', 'poses': [f'p{i}']}, 0.8 + i * 0.01) for i in range(6, 12)]

    class FakeCursor:
        def __init__(self):
            self.call_idx = 0
            self.rows = []
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def execute(self, sql, params):
            self.call_idx += 1
            if self.call_idx == 1:
                self.rows = tier1
            elif self.call_idx == 2:
                self.rows = tier2
            elif self.call_idx == 3:
                self.rows = tier3
            else:
                self.rows = []
        async def fetchall(self):
            return self.rows

    class FakeConn:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        def cursor(self): return FakeCursor()

    class FakePool:
        def connection(self): return FakeConn()

    async def fake_pool():
        return FakePool()

    class FakeClient:
        async def post(self, url, json, timeout):
            if url.endswith('/v1/embeddings'):
                return Response(200, {'data': [{'embedding': [0.1, 0.2, 0.3]}]})
            if url.endswith('/v1/rerank'):
                docs = json['documents']
                return Response(200, {
                    'results': [
                        {'index': idx, 'relevance_score': 0.01 + idx * 0.005}
                        for idx in range(len(docs))
                    ]
                })
            raise AssertionError(f'Unexpected URL: {url}')

    context['get_db_pool'] = fake_pool
    poses_6 = await context['retrieve_ranked_poses'](
        FakeClient(),
        {'subject_count': 2, 'available_supports': ['ground'], 'available_props': []},
        'Casual',
        top_k=None,  # defaults to 6
    )
    assert len(poses_6) == 6, f'Expected 6 poses by default, got {len(poses_6)}'
    assert len({p['filename'] for p in poses_6}) == 6

    poses_12 = await context['retrieve_ranked_poses'](
        FakeClient(),
        {'subject_count': 2, 'available_supports': ['ground'], 'available_props': []},
        'Casual',
        top_k=12,
    )
    assert len(poses_12) == 12, f'Expected 12 poses for prefetch, got {len(poses_12)}'
    assert poses_12[0]['relevance_score'] > poses_12[-1]['relevance_score']
    print('PASS Stage-1 retrieval: always fills 6 default / 12 prefetch even when all scores < threshold')


async def test_benchmark_recording_and_query():
    inserted = []

    class FakeCursor:
        def __init__(self):
            self.last_sql = ''
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def execute(self, sql, params=None):
            self.last_sql = sql
            if 'INSERT INTO ai_benchmarks' in sql:
                inserted.append(params)
        async def fetchall(self):
            if 'GROUP BY stage' in self.last_sql:
                return [('stage1_candidates', 2, 2, 0, 412.5, 400.0, 424.0, 425.0)]
            return [(1, 'bench-1', 'benchmark_tool', 'stage1_candidates', 'ok', 200, 400.0, 390.0, {'total': 390.0}, {'vlm': 'qwen'}, {'candidate_count': 12}, None, '2026-12-07T09:00:00Z')]

    class FakeConn:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        def cursor(self): return FakeCursor()

    class FakePool:
        def connection(self): return FakeConn()

    async def fake_pool():
        return FakePool()

    context['get_db_pool'] = fake_pool
    context['_benchmark_table_ready'] = False
    context['config'].enable_live_benchmarks = True
    try:
        await context['record_ai_benchmark'](
            stage='stage1_candidates',
            total_ms=410.25,
            server_total_ms=395.0,
            breakdown_ms={'analysis': 200.0, 'retrieval': 195.0, 'total': 395.0},
            model_info={'vlm': 'qwen-3.5-9b-vision'},
            meta={'candidate_count': 12},
            source='live',
        )
        assert len(inserted) == 1
        assert inserted[0][2] == 'stage1_candidates'
        assert inserted[0][5] == 410.25

        report = await context['get_benchmarks_endpoint'](stage='stage1_candidates', limit=10)
        assert report['summary'][0]['stage'] == 'stage1_candidates'
        assert report['summary'][0]['avg_ms'] == 412.5
        assert len(report['recent']) == 1
    finally:
        context['config'].enable_live_benchmarks = False
    print('PASS benchmark DB: records live timings and queries aggregated ai_benchmarks summary')


def test_benchmark_cli_helpers():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.benchmark_ai import extract_timings_ms, format_summary_table, make_synthetic_jpeg

    srv_ms, breakdown = extract_timings_ms({'timings_sec': {'analysis': 0.5, 'retrieval': 0.25, 'total': 0.75, 'image_edge_used': 512}})
    assert srv_ms == 750.0
    assert breakdown == {'analysis': 500.0, 'retrieval': 250.0, 'total': 750.0}
    table = format_summary_table([('stage1_candidates', 3, 3, 0, 510.2, 490.0, 530.5, 532.0)])
    assert 'stage1_candidates' in table and '510.20' in table
    assert len(make_synthetic_jpeg('subject', (200, 200, 200))) > 100
    print('PASS benchmark CLI helpers: timing extraction, synthetic JPEG, and table formatting')


async def test_yolo_skeleton_and_system1_validate():
    def make_person():
        kps = [
            [0.50, 0.15, 0.95], [0.48, 0.13, 0.95], [0.52, 0.13, 0.95], [0.46, 0.15, 0.90], [0.54, 0.15, 0.90],
            [0.42, 0.28, 0.95], [0.58, 0.28, 0.95], [0.36, 0.42, 0.95], [0.64, 0.42, 0.95], [0.32, 0.56, 0.95], [0.68, 0.56, 0.95],
            [0.44, 0.55, 0.95], [0.56, 0.55, 0.95], [0.43, 0.75, 0.95], [0.57, 0.75, 0.95], [0.42, 0.92, 0.95], [0.58, 0.92, 0.95],
        ]
        return {'confidence': 0.95, 'center_x': 0.5, 'keypoints': kps, 'angles': compute_pose_angles(kps)}

    ref_skel = {'person_count': 1, 'persons': [make_person()]}
    live_skel = {'person_count': 1, 'persons': [make_person()]}
    ref_b64, live_b64, summary = summarize_skeleton_comparison(ref_skel, live_skel)
    assert len(ref_b64) > 100 and len(live_b64) > 100
    assert 'Matched pair ref#1 <-> live#1 angles:' in summary

    class FakeClient:
        async def post(self, url, json=None, timeout=None):
            assert url == 'http://mock-router/v1/systemone'
            return httpx.Response(200, json={
                'answers': {
                    'head_torso_ok': {'choice': 'yes', 'probabilities': {'yes': 0.91, 'no': 0.09}},
                    'left_arm_ok': {'choice': 'yes', 'probabilities': {'yes': 0.85, 'no': 0.15}},
                    'right_arm_ok': {'choice': 'no', 'probabilities': {'yes': 0.20, 'no': 0.80}},
                    'left_leg_ok': {'choice': 'yes', 'probabilities': {'yes': 0.88, 'no': 0.12}},
                    'right_leg_ok': {'choice': 'yes', 'probabilities': {'yes': 0.80, 'no': 0.20}},
                }
            })

    async def fake_ready(_client, _model):
        return 0.0

    context['get_http_client'] = lambda: FakeClient()
    context['ensure_model_ready'] = fake_ready
    try:
        # 1. Tolerant angle delta (~10 deg <= 15 deg tolerance) passes even if System-1 says 'no' on right_arm
        slightly_shifted = make_person()
        slightly_shifted['angles'] = {**slightly_shifted['angles'], 'right_elbow': slightly_shifted['angles']['right_elbow'] - 10.0}
        tol_res = await context['evaluate_skeleton_alignment'](
            ref_skel, {'person_count': 1, 'persons': [slightly_shifted]}, expected_people=1
        )
        assert tol_res.group_status['right_arm'] is True
        assert tol_res.bone_status['6-8'] is True

        # 2. Large mismatch (> 15 deg) + System-1 'no' marks right_arm False (red)
        large_mismatch = make_person()
        large_mismatch['angles'] = {**large_mismatch['angles'], 'right_elbow': 35.0}
        res = await context['evaluate_skeleton_alignment'](
            ref_skel, {'person_count': 1, 'persons': [large_mismatch]}, expected_people=1
        )
        assert res.person_detected is True
        assert res.group_status['left_arm'] is True
        assert res.group_status['right_arm'] is False
        assert res.bone_status['5-7'] is True
        assert res.bone_status['6-8'] is False
        assert res.live_person_bone_status[0]['5-7'] is True
        assert res.live_person_bone_status[0]['6-8'] is False
        assert res.all_correct is False

        # 3. Fewer people in live frame (1 vs 2 expected) still validates slot 0 green/red & slot 1 red
        p_left = make_person()
        p_left['center_x'] = 0.3
        p_right = make_person()
        p_right['center_x'] = 0.7
        duo_ref = {'person_count': 2, 'persons': [p_left, p_right]}
        duo_res = await context['evaluate_skeleton_alignment'](
            duo_ref, {'person_count': 1, 'persons': [p_left]}, expected_people=2
        )
        assert duo_res.person_detected is True
        assert len(duo_res.person_bone_status) == 2
        assert duo_res.person_bone_status[0]['5-7'] is True
        assert duo_res.person_bone_status[1]['5-7'] is False
        assert len(duo_res.live_person_bone_status) == 1
        assert duo_res.live_person_bone_status[0]['5-7'] is True

        empty_res = await context['evaluate_skeleton_alignment'](ref_skel, {'person_count': 0, 'persons': []}, expected_people=1)
        assert empty_res.person_detected is False
        assert empty_res.all_correct is False

        # 4. compute_yolo_pose_score unit checks
        exact_score, _ = compute_yolo_pose_score(ref_skel, {'person_count': 1, 'persons': [make_person()]}, tolerance_deg=15.0)
        assert exact_score == 100.0
        tol_score, _ = compute_yolo_pose_score(ref_skel, {'person_count': 1, 'persons': [slightly_shifted]}, tolerance_deg=15.0)
        assert tol_score == 100.0
        half_off = make_person()
        half_off['angles'] = {**half_off['angles'], 'right_elbow': half_off['angles']['right_elbow'] - 45.0}
        graded_score, _ = compute_yolo_pose_score(ref_skel, {'person_count': 1, 'persons': [half_off]}, tolerance_deg=15.0)
        assert graded_score == 90.0  # 4 groups at 100.0 + right_arm at 50.0 -> 450/5 = 90.0
        zero_score, _ = compute_yolo_pose_score(ref_skel, {'person_count': 0, 'persons': []}, tolerance_deg=15.0)
        assert zero_score == 0.0
        none_score, _ = compute_yolo_pose_score({'person_count': 0, 'persons': []}, ref_skel)
        assert none_score is None
    finally:
        context['ensure_model_ready'] = REAL_ENSURE_MODEL_READY
    print('PASS YOLO skeleton geometry + compute_yolo_pose_score + System-1 per-bone validation')


async def test_stage2_person_count_retry_and_best_deviation():
    import tempfile
    img_bytes = make_image(256, 256)
    with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tmp:
        tmp.write(img_bytes)
        pose_path = tmp.name

    orig_fetch = context.get('_fetch_pose_record')
    orig_client = context.get('get_http_client')
    orig_extract = context.get('extract_skeleton_from_bytes')

    async def fake_fetch(filename):
        return pose_path, {'support': 'ground', 'shot': 'full_body', 'angle': 'eye_level', 'poses': []}

    async def run_case(sequence_b64_and_counts):
        calls = []

        class Client:
            async def post(self, url, data=None, files=None, timeout=None):
                idx = len(calls)
                calls.append(data)
                b64, _ = sequence_b64_and_counts[idx]
                return Response(200, {'data': [{'b64_json': b64}]})

        counts_by_b64 = {b64: cnt for b64, cnt in sequence_b64_and_counts}

        def fake_extract(raw_bytes, **kwargs):
            b64 = base64.b64encode(raw_bytes).decode()
            cnt = counts_by_b64[b64]
            return {'person_count': min(4, cnt), 'raw_person_count': cnt, 'persons': []}

        context['_fetch_pose_record'] = fake_fetch
        context['get_http_client'] = lambda: Client()
        context['extract_skeleton_from_bytes'] = fake_extract

        res = await context['run_stage2_preview'](
            img_bytes,
            img_bytes,
            'pose_05.jpg',
            analysis={
                'bg_desc': 'park',
                'placement_hint': '',
                'subject_count': 4,
                'subject_descs': ['a woman', 'a woman', 'a man', 'a woman'],
            },
        )
        return res, calls

    try:
        b1 = base64.b64encode(b'attempt-1').decode()
        b2 = base64.b64encode(b'attempt-2').decode()

        # 1. Exact match on first try -> no retry
        res_ok, calls_ok = await run_case([(b1, 4)])
        assert len(calls_ok) == 1
        assert res_ok.image_b64 == b1

        # 2. Retry once: attempt1=6 (diff=2), attempt2=5 (diff=1) -> picks attempt2
        res_better, calls_better = await run_case([(b1, 6), (b2, 5)])
        assert len(calls_better) == 2
        assert res_better.image_b64 == b2
        assert '"seed":' in calls_better[1]['prompt']

        # 3. Retry once: attempt1=5 (diff=1), attempt2=6 (diff=2) -> keeps attempt1
        res_keep, calls_keep = await run_case([(b1, 5), (b2, 6)])
        assert len(calls_keep) == 2
        assert res_keep.image_b64 == b1

        # 4. Retry once: attempt1=3 (diff=1), attempt2=4 (diff=0) -> picks attempt2
        res_fixed, calls_fixed = await run_case([(b1, 3), (b2, 4)])
        assert len(calls_fixed) == 2
        assert res_fixed.image_b64 == b2
    finally:
        if orig_fetch is not None:
            context['_fetch_pose_record'] = orig_fetch
        if orig_client is not None:
            context['get_http_client'] = orig_client
        if orig_extract is not None:
            context['extract_skeleton_from_bytes'] = orig_extract
        Path(pose_path).unlink(missing_ok=True)
    print('PASS Stage-2 YOLO person-count check: max 1 retry and picks smallest deviation')


if __name__ == '__main__':
    asyncio.run(test_validation())
    asyncio.run(test_similarity_retry_and_model_readiness())
    asyncio.run(test_similarity_gates())
    test_build_qwen_prompt()
    asyncio.run(test_stage2_person_count_retry_and_best_deviation())
    asyncio.run(test_model_readiness_is_single_flight())
    asyncio.run(test_router_busy_is_preserved())
    asyncio.run(test_retrieve_ranked_poses_keeps_full_top_k_when_below_threshold())
    asyncio.run(test_benchmark_recording_and_query())
    test_benchmark_cli_helpers()
    asyncio.run(test_yolo_skeleton_and_system1_validate())
