"""Stand-alone Stage-0/3 regression tests using only Pillow/FastAPI/httpx already in environment.
Loads selected Python functions through AST so PostgreSQL packages/server are not needed.
Run: python3 tests/test_v17_ai.py
"""
import ast
import asyncio
import base64
import io
import json
import re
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
    'normalize_to_jpeg_bytes', '_prepare_similarity_images', '_is_context_overflow',
    '_extract_expected_score', '_extract_expected_pct', '_choice_matches',
    '_bind_subject_tokens', '_strip_pose_location_bias', 'build_qwen_prompt',
    'validate_upload_endpoint', 'evaluate_capture_similarity',
    'SimilarityBreakdown', 'CaptureSimilarityResponse', 'ImageValidationResponse',
    '_raise_with_detail', 'preload_llama_model', 'ensure_model_ready',
}
NODES = []
for item in TREE.body:
    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and item.name in WANTED:
        item.decorator_list = []
        NODES.append(item)
context = {
    'asyncio': asyncio, 'base64': base64, 'io': io, 're': re, 'Image': Image,
    'UnidentifiedImageError': __import__('PIL').UnidentifiedImageError,
    'HTTPException': HTTPException, 'File': lambda x: None, 'Form': lambda x: None,
    'BaseModel': BaseModel, 'Any': __import__('typing').Any,
    'time': time, 'httpx': httpx,
    '_model_readiness_locks': {}, '_model_readiness_state': {},
    'config': SimpleNamespace(
        router_url='http://mock-router',
        sys1_model='d1-omni-2b',
        upload_usability_min_score=1.5,
        upload_validate_max_edge=512,
        sys1_choice_min_prob=0.60,
        similarity_max_edge=512,
        similarity_retry_edge=256,
        similarity_pass_threshold=78.0,
        similarity_pose_min_threshold=70.0,
        similarity_person_min_prob=0.65,
        vlm_model='qwen-3.5-9b-vision',
        router_admin_token='router-secret',
    ),
}
exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)] + NODES, type_ignores=[])), str(SOURCE), 'exec'), context)
context['CaptureSimilarityResponse'].model_rebuild(_types_namespace=context)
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
    for entry in payload.get('state', []):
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
    class Client:
        def __init__(self): self.calls=[]
        async def post(self, url, json, timeout):
            self.calls.append(json)
            if len(self.calls) == 1:
                check_image_sizes(json, 512, 85)
                return Response(422, {'error': 'input (42028 tokens) is too large to process; increase physical batch size'})
            check_image_sizes(json, 256, 85)
            answers = {
                'has_person_in_captured': {'choice': 'yes', 'probabilities': {'yes': 0.95, 'no': 0.05}},
                'subject_count_match': {'choice': 'yes', 'probabilities': {'yes': 0.92, 'no': 0.08}},
                **{field: {'score': 2.8} for field in ['pose_alignment','framing_and_angle','scene_and_background','overall_visual_match']},
            }
            return Response(200, {'answers': answers})
    client = Client()
    context['get_http_client'] = lambda: client
    async def ready(client, model_name):
        assert model_name == 'd1-omni-2b'
        await event.wait()
        return 0.01
    context['ensure_model_ready'] = ready
    def raise_with_detail(res, where):
        if res.is_error: raise HTTPException(status_code=502, detail=res.text)
    context['_raise_with_detail'] = raise_with_detail
    task=asyncio.create_task(context['evaluate_capture_similarity'](make_image(), make_image()))
    await asyncio.sleep(0.03)
    assert len(client.calls) == 0, 'Similarity started before model preload completed'
    event.set()
    result=await task
    assert len(client.calls) == 2
    assert result.timings_sec['retried_at_smaller_size'] == 1.0
    assert result.timings_sec['image_edge_used'] == 256.0
    assert result.passed is True
    assert result.threshold == 78.0
    print('PASS Stage-3: waits for requested model, 512px q85 first, 256px q85 retry on token overflow')


async def test_similarity_gates():
    async def ready(client, model_name):
        return 0.0
    context['ensure_model_ready'] = ready
    context['_raise_with_detail'] = lambda res, where: None

    class StaticClient:
        def __init__(self, answers):
            self.answers = answers
            self.last_payload = None
        async def post(self, url, json, timeout):
            self.last_payload = json
            return Response(200, {'answers': self.answers})

    evaluate = context['evaluate_capture_similarity']

    # 1. Empty background (no person), even if model gives ~73% raw scores
    context['get_http_client'] = lambda: StaticClient({
        'has_person_in_captured': {'choice': 'no', 'probabilities': {'yes': 0.1, 'no': 0.9}},
        'subject_count_match': {'choice': 'no', 'probabilities': {'yes': 0.1, 'no': 0.9}},
        'pose_alignment': {'score': 2.2},
        'framing_and_angle': {'score': 2.2},
        'scene_and_background': {'score': 2.3},
        'overall_visual_match': {'score': 2.3},
    })
    res_empty = await evaluate(make_image(), make_image(), expected_people=1)
    assert res_empty.has_person is False
    assert res_empty.passed is False
    assert res_empty.gate_reason == 'no_person_detected'
    assert res_empty.breakdown.pose_alignment == 0.0
    assert res_empty.breakdown.framing_and_angle == 0.0
    assert res_empty.breakdown.overall_visual_match == 0.0
    assert res_empty.similarity_score <= 10.0

    # 2. Low-confidence person detection must also fail closed
    context['get_http_client'] = lambda: StaticClient({
        'has_person_in_captured': {'choice': 'yes', 'probabilities': {'yes': 0.55, 'no': 0.45}},
        'subject_count_match': {'choice': 'yes', 'probabilities': {'yes': 0.8, 'no': 0.2}},
        'pose_alignment': {'score': 2.5},
        'framing_and_angle': {'score': 2.5},
        'scene_and_background': {'score': 2.5},
        'overall_visual_match': {'score': 2.5},
    })
    res_uncertain = await evaluate(make_image(), make_image())
    assert res_uncertain.has_person is False
    assert res_uncertain.passed is False
    assert res_uncertain.gate_reason == 'no_person_detected'

    # 3. Wrong person count must cap pose & total score
    context['get_http_client'] = lambda: StaticClient({
        'has_person_in_captured': {'choice': 'yes', 'probabilities': {'yes': 0.95, 'no': 0.05}},
        'subject_count_match': {'choice': 'no', 'probabilities': {'yes': 0.2, 'no': 0.8}},
        'pose_alignment': {'score': 2.8},
        'framing_and_angle': {'score': 2.8},
        'scene_and_background': {'score': 2.8},
        'overall_visual_match': {'score': 2.8},
    })
    res_count = await evaluate(make_image(), make_image(), expected_people=2)
    assert res_count.has_person is True
    assert res_count.subject_count_match is False
    assert res_count.passed is False
    assert res_count.gate_reason == 'subject_count_mismatch'
    assert res_count.breakdown.pose_alignment <= 35.0
    assert res_count.similarity_score <= 45.0

    # 4. Total >= 78% but pose_alignment < 70% must fail with pose_below_minimum
    context['get_http_client'] = lambda: StaticClient({
        'has_person_in_captured': {'choice': 'yes'},
        'subject_count_match': {'choice': 'yes'},
        'pose_alignment': {'score': 1.8},      # 60.0%
        'framing_and_angle': {'score': 3.0},   # 100.0%
        'scene_and_background': {'score': 3.0},# 100.0%
        'overall_visual_match': {'score': 3.0},# 100.0%
    })
    res_pose_floor = await evaluate(make_image(), make_image())
    assert res_pose_floor.similarity_score == 78.0
    assert res_pose_floor.passed is False
    assert res_pose_floor.gate_reason == 'pose_below_minimum'

    # 5. pose_template mode ignores studio background mismatch
    context['get_http_client'] = lambda: StaticClient({
        'has_person_in_captured': {'choice': 'yes'},
        'subject_count_match': {'choice': 'yes'},
        'pose_alignment': {'score': 2.7},      # 90.0%
        'framing_and_angle': {'score': 2.55},  # 85.0%
        'scene_and_background': {'score': 0.0},# 0.0%
        'overall_visual_match': {'score': 2.4},# 80.0%
    })
    res_template = await evaluate(make_image(), make_image(), reference_mode='pose_template')
    assert res_template.reference_mode == 'pose_template'
    assert res_template.similarity_score == 87.8
    assert res_template.passed is True
    print('PASS Stage-3 gates: no_person_detected, subject_count_mismatch, pose_below_minimum, pose_template')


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

    # Ground support + sofa landmark in placement_hint must NOT be stripped, and multi-subject uses plural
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
            'group_prompt': '{subject_1} and {subject_2} leaning slightly together',
            'poses': [],
        },
    )
    assert 'next to the sofa' in p_group
    assert 'all 2 subjects' in p_group
    assert 'Include all 2 subjects clearly' in p_group
    print('PASS Stage-2 prompt: airborne, hands_occupied precision, placement_hint conflict, multi-subject')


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


if __name__ == '__main__':
    asyncio.run(test_validation())
    asyncio.run(test_similarity_retry_and_model_readiness())
    asyncio.run(test_similarity_gates())
    test_build_qwen_prompt()
    asyncio.run(test_model_readiness_is_single_flight())
    asyncio.run(test_router_busy_is_preserved())
