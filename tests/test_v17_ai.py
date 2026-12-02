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
    'preload_llama_model', 'rewarm_vlm_stack', '_schedule_background',
    'schedule_model_warmup', 'wait_for_model_warmup',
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
    '_model_warmup_lock': asyncio.Lock(), '_model_warmup_task': None,
    '_background_tasks': set(),
    '_model_warmup_state': {'status': 'idle', 'completed_at': None, 'error': None},
    'config': SimpleNamespace(router_url='http://mock-router', sys1_model='d1-omni-2b',
                             similarity_max_edge=192, similarity_retry_edge=128,
                             similarity_pass_threshold=70, vlm_model='qwen-3.5-9b-vision'),
}
exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)] + NODES, type_ignores=[])), str(SOURCE), 'exec'), context)
context['CaptureSimilarityResponse'].model_rebuild(_types_namespace=context)
REAL_WAIT_FOR_MODEL_WARMUP = context['wait_for_model_warmup']


def make_image(width=1280, height=960):
    img = Image.new('RGB', (width, height), (180, 130, 220))
    buff = io.BytesIO(); img.save(buff, 'PNG'); return buff.getvalue()


def check_image_sizes(payload, limit):
    for entry in payload['state']:
        if entry['type'] != 'image_url': continue
        encoded = entry['image_url']['url'].split(',', 1)[1]
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
            assert max(image.size) <= limit, f'Not resized under {limit}: {image.size}'


class FakeUpload:
    async def read(self): return make_image()


class Response:
    def __init__(self, status_code, data):
        self.status_code = status_code
        self._data = data
        self.is_error = status_code >= 400
        self.text = json.dumps(data)
        self.request = SimpleNamespace(url='http://mock-router/v1/systemone')
    def json(self): return self._data


async def test_validation():
    class Client:
        def __init__(self, answers): self.answers = answers; self.calls = []
        async def post(self, url, json, timeout):
            self.calls.append(json)
            check_image_sizes(json, 224)
            return Response(200, {'answers': self.answers})
    answers = dict(valid={'choice': 'yes'}, usability={'score': 2.4},
                   people_count_match={'choice': 'yes'}, full_body_visible={'choice': 'yes'})
    client = Client(answers)
    context['get_http_client'] = lambda: client
    async def warm(): return 0
    context['wait_for_model_warmup'] = warm
    context['_raise_with_detail'] = lambda res, where: None
    check = context['validate_upload_endpoint']
    ok = await check(image=FakeUpload(), kind='group', people_count=4)
    assert ok.valid and ok.usability_score == 2.4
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
    print('PASS Stage-0: actual AI requests, people/full-body checks, fail-closed, 224px')


async def test_similarity_retry_and_warmup():
    event = asyncio.Event()
    class Client:
        def __init__(self): self.calls=[]
        async def post(self, url, json, timeout):
            self.calls.append(json)
            if len(self.calls) == 1:
                check_image_sizes(json, 192)
                return Response(422, {'error': 'input (42028 tokens) is too large to process; increase physical batch size'})
            check_image_sizes(json, 128)
            answers={field: {'score': 2.8} for field in ['pose_alignment','framing_and_angle','scene_and_background','overall_visual_match']}
            return Response(200, {'answers': answers})
    client = Client()
    context['get_http_client'] = lambda: client
    async def wait(): await event.wait(); return 0.01
    context['wait_for_model_warmup'] = wait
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
    print('PASS Stage-3: waits for preload, 192px first, 128px retry on token overflow')


async def test_preload_schedule_and_wait():
    class Client:
        def __init__(self): self.models = []
        async def post(self, url, json, timeout):
            assert url.endswith('/v1/models/load')
            await asyncio.sleep(0.02)
            self.models.append(json['model'])
            return Response(200, {'status': 'loaded'})
    client = Client()
    context['_model_warmup_task'] = None
    context['_model_warmup_state'] = {'status': 'idle', 'completed_at': None, 'error': None}
    context['wait_for_model_warmup'] = REAL_WAIT_FOR_MODEL_WARMUP
    task = context['schedule_model_warmup'](client)
    assert not task.done(), 'Warmup should start asynchronously'
    took = await context['wait_for_model_warmup']()
    assert task.done()
    assert took >= 0.02
    assert client.models == ['d1-omni-2b', 'qwen-3.5-9b-vision']
    assert context['_model_warmup_state']['status'] == 'ready'
    # The actual Stage 2 source must schedule warmup AFTER image generation returns.
    src = SOURCE.read_text()
    stage2 = src[src.index('async def run_stage2_preview('):src.index('# STAGE 3:')]
    assert stage2.index('/v1/images/edits') < stage2.index('schedule_model_warmup(client)')
    print('PASS lifecycle: warmup scheduled after generation and awaited before similarity')


if __name__ == '__main__':
    asyncio.run(test_validation())
    asyncio.run(test_similarity_retry_and_warmup())
    asyncio.run(test_preload_schedule_and_wait())
