"""Stand-alone Stage-0/3 regression tests using only Pillow/FastAPI/httpx already in environment.
Loads selected Python functions through AST so PostgreSQL packages/server are not needed.
Run: python3 tests/test_v17_ai.py
"""
import ast
import asyncio
import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace
import time
import httpx
from fastapi import HTTPException
from PIL import Image
from pydantic import BaseModel

SOURCE = Path(__file__).resolve().parents[1] / 'backend/ai/pose_pipeline_plugin.py'
TREE = ast.parse(SOURCE.read_text())
WANTED = {
    'normalize_to_jpeg_bytes', '_prepare_similarity_images', '_is_context_overflow',
    '_extract_expected_pct', 'validate_upload_endpoint', 'evaluate_capture_similarity',
    'SimilarityBreakdown', 'CaptureSimilarityResponse', 'ImageValidationResponse',
    '_raise_with_detail', 'preload_llama_model', 'ensure_model_ready',
}
NODES = []
for item in TREE.body:
    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and item.name in WANTED:
        item.decorator_list = []
        NODES.append(item)
context = {
    'asyncio': asyncio, 'base64': base64, 'io': io, 'Image': Image,
    'UnidentifiedImageError': __import__('PIL').UnidentifiedImageError,
    'HTTPException': HTTPException, 'File': lambda x: None, 'Form': lambda x: None,
    'BaseModel': BaseModel, 'Any': __import__('typing').Any,
    'time': time, 'httpx': httpx,
    '_model_readiness_locks': {}, '_model_readiness_state': {},
    'config': SimpleNamespace(router_url='http://mock-router', sys1_model='d1-omni-2b',
                              similarity_max_edge=512, similarity_retry_edge=128,
                              similarity_pass_threshold=70, vlm_model='qwen-3.5-9b-vision',
                              router_admin_token='router-secret'),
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
            check_image_sizes(json, 384, 80)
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
    answers['people_count_match'] = {'choice': 'no'}
    assert not (await check(image=FakeUpload(), kind='group', people_count=4)).valid
    answers['people_count_match'] = {'choice': 'yes'}
    answers.pop('full_body_visible')
    assert not (await check(image=FakeUpload(), kind='group', people_count=4)).valid
    answers.pop('people_count_match')
    assert not (await check(image=FakeUpload(), kind='group', people_count=4)).valid
    answers['has_people'] = {'choice': 'yes'}
    assert not (await check(image=FakeUpload(), kind='background', people_count=None)).valid
    answers['has_people'] = {'choice': 'no'}
    assert (await check(image=FakeUpload(), kind='background', people_count=None)).valid
    try: await check(image=FakeUpload(), kind='group', people_count=None)
    except HTTPException as e: assert e.status_code == 422
    else: raise AssertionError('Missing people_count was not rejected')
    print('PASS Stage-0: actual AI requests, people/full-body checks, fail-closed, 384px q80')


async def test_similarity_retry_and_model_readiness():
    event = asyncio.Event()
    class Client:
        def __init__(self): self.calls=[]
        async def post(self, url, json, timeout):
            self.calls.append(json)
            if len(self.calls) == 1:
                check_image_sizes(json, 512, 85)
                return Response(422, {'error': 'input (42028 tokens) is too large to process; increase physical batch size'})
            check_image_sizes(json, 128, 85)
            answers={field: {'score': 2.8} for field in ['pose_alignment','framing_and_angle','scene_and_background','overall_visual_match']}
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
    assert result.timings_sec['image_edge_used'] == 128.0
    print('PASS Stage-3: waits for requested model, 512px q85 first, 128px q85 retry on token overflow')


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
    asyncio.run(test_model_readiness_is_single_flight())
    asyncio.run(test_router_busy_is_preserved())
