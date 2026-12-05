import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { state, inputsReady } from '../js/state.js';
import { evaluateUploadPhoto } from '../js/services/input-photo-validation.js';
import { validateSingleImage, API_CONFIG } from '../js/services/ai.js';
import { CreateSessionWizard } from '../js/components/CreateSessionWizard.js';

const SAMPLE = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';

test('Uploaded files never pass without genuine AI results', () => {
  state.wizardStep = 3;
  state.people = 3;
  state.backgroundPhoto = SAMPLE;
  state.groupPhoto = SAMPLE;
  state.aiValidation = { background: null, group: null };
  state.isUploading = { background: false, group: false };
  assert.equal(inputsReady(), false);
  assert.equal(evaluateUploadPhoto('background', true, null, false).status, 'unchecked');
  assert.match(CreateSessionWizard(), /request-suggestions"[^>]+disabled/);
  state.aiValidation = { background: { valid: true }, group: { valid: true, validatedPeopleCount: 3 } };
  assert.equal(inputsReady(), true);
  state.people = 4;
  assert.equal(inputsReady(), false, 'Changing people count invalidates group verification');
  state.people = 3;
  state.aiValidation.group.valid = false;
  assert.equal(inputsReady(), false, 'AI-rejected group is blocked');
  state.aiValidation.group = { valid: false, serviceError: true, issues: ['AI offline'] };
  assert.match(CreateSessionWizard(), /AI chưa thể kiểm tra ảnh/);
  assert.match(CreateSessionWizard(), /retry-input-validation/);
  state.aiValidation.group = { valid: true, validatedPeopleCount: 3 };
  state.isUploading.group = true;
  assert.equal(inputsReady(), false, 'In-flight AI requests block recommendations');
});

test('Stage-0 AI endpoint is POST and receives selected people_count', async () => {
  const before = globalThis.fetch;
  const oldBase = API_CONFIG.baseUrl;
  const received = [];
  globalThis.fetch = async (url, opts) => {
    received.push({ url, method: opts.method, body: opts.body });
    return { ok: true, status: 200, json: async () => ({ valid: true, usability_score: 2, issues: [] }) };
  };
  API_CONFIG.baseUrl = 'http://example.test';
  try {
    await validateSingleImage({ image: SAMPLE, kind: 'background' });
    await validateSingleImage({ image: SAMPLE, kind: 'group', peopleCount: 4 });
    assert.equal(received.length, 2);
    assert.ok(received.every((r) => r.method === 'POST' && r.url.endsWith('/api/v1/validate-upload')));
    assert.equal(received[0].body.get('kind'), 'background');
    assert.equal(received[0].body.get('people_count'), null);
    assert.equal(received[1].body.get('kind'), 'group');
    assert.equal(received[1].body.get('people_count'), '4');
  } finally {
    globalThis.fetch = before;
    API_CONFIG.baseUrl = oldBase;
  }
});

test('No simulated success mode or demo input decoder exists in production flow', () => {
  const app = fs.readFileSync(new URL('../js/app.js', import.meta.url), 'utf8');
  const wizard = fs.readFileSync(new URL('../js/components/CreateSessionWizard.js', import.meta.url), 'utf8');
  assert.ok(!app.includes('decodeDemoImage'));
  assert.ok(!app.includes('inputDemoScenario'));
  assert.ok(!wizard.includes('set-upload-demo'));
  assert.match(app, /validateInputPhoto\(target, result.dataUrl\)/);
  assert.match(app, /validateInputPhoto\(kind, image.dataUrl\)/);
  assert.match(app, /inputValidationControllers\[kind\]/);
  assert.ok(!fs.existsSync(new URL('../js/config/upload-demo-scenario.js', import.meta.url)));
});
