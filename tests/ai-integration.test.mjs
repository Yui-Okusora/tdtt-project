import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { createAiProxy } from "../backend/ai-proxy.mjs";
import { state, poseList, currentPose } from "../js/state.js";
import {
  fetchPoseCandidates,
  previewPose,
  evaluateCaptureSimilarity,
  extractPoseSkeleton,
  validatePoseSkeleton,
  normalizeSimilarityResult,
  checkAiHealth,
  API_CONFIG,
} from "../js/services/ai.js";
import { PoseCarousel } from "../js/components/PoseCarousel.js";
import { PoseDetailModal } from "../js/components/PoseDetailModal.js";
import { CameraScreen } from "../js/components/CameraScreen.js";
import { CreateSessionWizard } from "../js/components/CreateSessionWizard.js";
import { renderResult } from "../js/views/result.js";

const TINY_PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
const TINY_PNG_DATA_URL = `data:image/png;base64,${TINY_PNG_B64}`;

async function startTestServers() {
  // 1. Mock Python FastAPI AI server
  const received = [];
  const upstream = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const rawBody = Buffer.concat(chunks);
    received.push({
      method: req.method,
      url: req.url,
      contentType: req.headers["content-type"] || "",
      bodyLen: rawBody.length,
      body: rawBody.toString("latin1"),
    });

    if (req.url === "/api/v1/health" && req.method === "GET") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ status: "ok", service: "poseximi-ai-pipeline" }));
      return;
    }

    if (req.url === "/api/v1/benchmarks" && req.method === "GET") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          summary: [{ stage: "stage1_candidates", total_runs: 1, ok_runs: 1, error_runs: 0, avg_ms: 420.0, min_ms: 420.0, p95_ms: 420.0, max_ms: 420.0 }],
          recent: [],
        }),
      );
      return;
    }

    if (req.url === "/api/v1/pose-candidates" && req.method === "POST") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          validation: {
            bg_valid: { choice: "yes" },
            subj_valid: { choice: "yes" },
            bg_usability: { score: 3 },
            subject_usability: { score: 3 },
          },
          analysis: {
            bg_desc: "modern sunlit cafe with wooden table",
            bg_angle: "eye level",
            available_supports: ["seated", "ground"],
            available_props: ["chair", "table"],
            placement_hint: "seated near the sunlit window",
            subject_count: 2,
            subject_descs: ["a person in white shirt", "a person in denim jacket"],
            pose_search_query: "seated casual duo cafe",
          },
          candidate_poses: [
            {
              filename: "casual_pose_2_person_001265.jpg",
              relevance_score: 0.92,
              metadata: {
                shot: "medium_shot",
                angle: "eye_level",
                support: "seated",
                tags: ["casual", "cafe_vibe"],
                group_prompt: "Two friends leaning slightly toward each other with warm smiles.",
                poses: ["resting chin lightly on hand", "relaxed posture with one arm on table"],
              },
              preview_b64: TINY_PNG_B64,
            },
          ],
          timings_sec: { total: 0.42 },
        }),
      );
      return;
    }

    if (req.url === "/api/v1/preview" && req.method === "POST") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          selected_pose_filename: "casual_pose_2_person_001265.jpg",
          fabricated_prompt: "Composite two friends from Picture 2 into Picture 1...",
          timings_sec: { generation: 1.2, total: 1.3 },
          image_b64: TINY_PNG_B64,
        }),
      );
      return;
    }

    if (req.url === "/api/v1/similarity" && req.method === "POST") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          similarity_score: 84.5,
          passed: true,
          threshold: 78.0,
          has_person: true,
          subject_count_match: true,
          gate_reason: null,
          breakdown: {
            pose_alignment: 86.0,
            yolo_pose: 88.0,
            sys1_pose: 81.0,
            pose_details: 82.0,
            framing_and_angle: 0.0,
            scene_and_background: 0.0,
            overall_visual_match: 0.0,
          },
          coaching_title: "Gợi ý điều chỉnh từ VLM",
          coaching_tips: [
            "Đưa tay phải nhẹ lên gần vai và gập khuỷu tay khoảng 90 độ.",
            "Bước chân trái lên trước nửa bước để dáng đứng tự nhiên hơn.",
          ],
          raw_answers: {},
          timings_sec: { total: 0.25 },
        }),
      );
      return;
    }

    if (req.url === "/api/v1/pose-skeleton" && req.method === "POST") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          image_width: 384,
          image_height: 512,
          person_count: 1,
          persons: [
            {
              confidence: 0.94,
              center_x: 0.5,
              keypoints: Array.from({ length: 17 }, (_, i) => [0.5, 0.2 + i * 0.03, 0.9]),
              angles: { torso_tilt: 88.0, left_elbow: 155.0, right_elbow: 160.0 },
            },
          ],
          bones: [{ from: 5, to: 7, id: "5-7", group: "left_arm" }],
          timings_sec: { total: 0.02 },
        }),
      );
      return;
    }

    if (req.url === "/api/v1/validate-skeleton" && req.method === "POST") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          person_detected: true,
          expected_people: 2,
          detected_people: 1,
          group_status: {
            head_torso: true,
            left_arm: true,
            right_arm: false,
            left_leg: true,
            right_leg: true,
          },
          bone_status: { "5-7": true, "6-8": false },
          person_bone_status: [{ "5-7": true, "6-8": false }],
          live_person_bone_status: [{ "5-7": true, "6-8": false }],
          all_correct: false,
          raw_answers: {},
          timings_sec: { total: 0.12 },
        }),
      );
      return;
    }

    res.writeHead(404, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ detail: "Not found" }));
  });

  await new Promise((r) => upstream.listen(0, "127.0.0.1", r));
  const upstreamUrl = `http://127.0.0.1:${upstream.address().port}`;

  // 2. Node.js AI reverse proxy server (simulating backend/server.mjs)
  const handleAiProxy = createAiProxy({ aiBaseUrl: upstreamUrl });
  const gateway = http.createServer((req, res) => {
    if (req.url.startsWith("/api/v1")) return handleAiProxy(req, res);
    res.writeHead(404);
    res.end();
  });
  await new Promise((r) => gateway.listen(0, "127.0.0.1", r));
  const gatewayUrl = `http://127.0.0.1:${gateway.address().port}`;

  return {
    gatewayUrl,
    received,
    close: async () => {
      await new Promise((r) => gateway.close(r));
      await new Promise((r) => upstream.close(r));
    },
  };
}

test("Full AI pipeline (Stage 1 -> Stage 2 -> Stage 3) through Node proxy & frontend services", async (t) => {
  const srv = await startTestServers();
  t.after(srv.close);

  API_CONFIG.baseUrl = srv.gatewayUrl;
  t.after(() => {
    API_CONFIG.baseUrl = "";
  });

  // Health check
  const health = await checkAiHealth();
  assert.equal(health.status, "ok");

  // Stage 1: Pose candidates (default prefetch topK = 12)
  const stage1 = await fetchPoseCandidates({
    backgroundImage: TINY_PNG_DATA_URL,
    peopleImage: TINY_PNG_DATA_URL,
    people: 2,
    style: "Casual",
    topK: 12,
  });
  assert.equal(stage1.candidate_poses.length, 1);
  assert.equal(stage1.candidate_poses[0].filename, "casual_pose_2_person_001265.jpg");
  assert.match(srv.received.at(-1).contentType, /multipart\/form-data/);

  const benchRes = await fetch(`${srv.gatewayUrl}/api/v1/benchmarks`);
  assert.equal(benchRes.status, 200);
  const benchData = await benchRes.json();
  assert.equal(benchData.summary[0].stage, "stage1_candidates");

  // Populate frontend state as app.js does
  state.backgroundPhoto = TINY_PNG_DATA_URL;
  state.groupPhoto = TINY_PNG_DATA_URL;
  state.people = 2;
  state.aiValidation = { background: { valid: true }, group: { valid: true, validatedPeopleCount: 2 } };
  state.recommendationsReady = true;
  state.aiAnalysis = stage1.analysis;
  state.aiCandidates = stage1.candidate_poses.map((cand, idx) => ({
    id: cand.filename,
    filename: cand.filename,
    title: "Casual · Cafe vibe",
    description: cand.metadata.group_prompt,
    previewUrl: `data:image/png;base64,${cand.preview_b64}`,
    relevanceScore: cand.relevance_score,
    metadata: cand.metadata,
    variant: idx,
  }));

  state.aiPreviewByPose = {
    "casual_pose_2_person_001265.jpg": `data:image/png;base64,${TINY_PNG_B64}`,
  };
  state.aiPreviewStatusByPose = {
    "casual_pose_2_person_001265.jpg": "done",
  };

  assert.equal(poseList().length, 1);
  const carouselHtml = PoseCarousel();
  assert.match(carouselHtml, /px-pose-real-img/);
  assert.match(carouselHtml, /Xem tư thế/); // v12+ design omits numeric badges
  assert.doesNotMatch(carouselHtml, /Gợi ý bối cảnh AI/);

  const detailHtml = PoseDetailModal("casual_pose_2_person_001265.jpg");
  assert.doesNotMatch(detailHtml, /Two friends leaning slightly/);
  assert.doesNotMatch(detailHtml, /<h2>/);
  assert.doesNotMatch(detailHtml, /preview-pose/);
  assert.match(detailHtml, /select-pose/);

  // Stage 2: Preview composite
  const stage2 = await previewPose({
    poseId: "casual_pose_2_person_001265.jpg",
    selectedPoseFilename: "casual_pose_2_person_001265.jpg",
    people: 2,
    style: "Casual",
    backgroundImage: TINY_PNG_DATA_URL,
    peopleImage: TINY_PNG_DATA_URL,
    analysis: stage1.analysis,
  });
  assert.match(stage2.imageUrl, /^data:image\/png;base64,/);

  state.poseId = "casual_pose_2_person_001265.jpg";
  state.aiPreviewByPose[state.poseId] = stage2.imageUrl;
  state.previewImage = stage2.imageUrl;

  state.camera.stream = {};
  const camHtml = CameraScreen();
  assert.match(camHtml, /AI PREVIEW/);
  assert.match(camHtml, /px-pose-real-img/);
  assert.doesNotMatch(camHtml, /toggle-realtime-pose/);
  assert.doesNotMatch(camHtml, /refSkeletonCanvas/);
  const bottomBarHtml = camHtml.slice(camHtml.indexOf('class="px-camera-bottom"'));
  assert.match(bottomBarHtml, /toggle-pose-overlay/);
  state.camera.stream = null;

  // Realtime YOLO Pose skeleton extraction & System-1 skeleton validation
  const skel = await extractPoseSkeleton({
    image: stage2.imageUrl,
    peopleCount: 2,
  });
  assert.equal(skel.person_count, 1);
  assert.equal(skel.bones[0].id, "5-7");

  const skelValidation = await validatePoseSkeleton({
    referenceSkeleton: skel,
    liveSkeleton: skel,
    peopleCount: 2,
  });
  assert.equal(skelValidation.person_detected, true);
  assert.equal(skelValidation.bone_status["5-7"], true);
  assert.equal(skelValidation.bone_status["6-8"], false);
  assert.equal(skelValidation.person_bone_status[0]["5-7"], true);
  assert.equal(skelValidation.live_person_bone_status[0]["5-7"], true);

  // Stage 3: Capture similarity check
  state.capturedPhoto = TINY_PNG_DATA_URL;
  const stage3 = await evaluateCaptureSimilarity({
    previewImage: stage2.imageUrl,
    capturedImage: state.capturedPhoto,
    expectedPeople: 2,
    referenceMode: "composite",
  });
  assert.equal(stage3.similarity_score, 84.5);
  assert.equal(stage3.breakdown.yolo_pose, 88);
  assert.equal(stage3.breakdown.sys1_pose, 81);
  assert.equal(stage3.breakdown.pose_details, 82);
  assert.equal(stage3.passed, true);
  assert.equal(stage3.threshold, 78);
  assert.match(srv.received.at(-1).body, /name="expected_people"[\r\n]+2/);
  assert.match(srv.received.at(-1).body, /name="reference_mode"[\r\n]+composite/);

  state.similarityResult = stage3;
  const resultHtml = renderResult();
  assert.match(resultHtml, /84\.5%/);
  assert.match(resultHtml, /Đạt chuẩn/);
  assert.match(resultHtml, /Gợi ý điều chỉnh từ VLM/);
  assert.match(resultHtml, /gập khuỷu tay khoảng 90 độ/);
  assert.match(resultHtml, /<div class="px-similarity-meters" hidden/);

  // System-1 422 validation alert rendering in wizard
  state.wizardStep = 3;
  state.aiValidationError = {
    message: "Input images failed System-1 quality gate",
    validation: { bg_valid: { choice: "no" } },
  };
  const wizardHtml = CreateSessionWizard();
  assert.match(wizardHtml, /px-demo-result|px-ai-validation-alert/); // v15 demo mode replaces AI warning with configured status

  // Reset state cleanly
  state.aiCandidates = [];
  state.aiPreviewByPose = {};
  state.aiPreviewStatusByPose = {};
  state.aiAnalysis = null;
  state.aiValidationError = null;
  state.similarityResult = null;
  state.previewImage = null;
  state.capturedPhoto = null;
  state.poseId = null;
  state.camera.stream = null;
});

test("frontend exposes retry guidance for router busy responses", async (t) => {
  const originalFetch = globalThis.fetch;
  const originalBaseUrl = API_CONFIG.baseUrl;
  t.after(() => {
    globalThis.fetch = originalFetch;
    API_CONFIG.baseUrl = originalBaseUrl;
  });
  API_CONFIG.baseUrl = "http://mock-gateway";
  globalThis.fetch = async () => new Response(
    JSON.stringify({ detail: { message: "GPU request queue is full", code: "AI_BUSY" } }),
    { status: 503, headers: { "Retry-After": "2", "Content-Type": "application/json" } },
  );

  await assert.rejects(
    fetchPoseCandidates({
      backgroundImage: TINY_PNG_DATA_URL,
      peopleImage: TINY_PNG_DATA_URL,
      people: 1,
    }),
    (error) => error.status === 503 && error.message.includes("2 giây"),
  );
});

test("AI proxy returns clean 502 JSON when Python AI backend is offline", async (t) => {
  const handleAiProxy = createAiProxy({ aiBaseUrl: "http://127.0.0.1:59999" });
  const gateway = http.createServer((req, res) => handleAiProxy(req, res));
  await new Promise((r) => gateway.listen(0, "127.0.0.1", r));
  t.after(() => new Promise((r) => gateway.close(r)));

  const res = await fetch(`http://127.0.0.1:${gateway.address().port}/api/v1/health`);
  assert.equal(res.status, 502);
  const body = await res.json();
  assert.equal(body.code, "AI_BACKEND_UNAVAILABLE");
});

test("Stage-3 client guard rejects empty-scene scores, enforces 78% / pose 70%, and renders clear UI badges", () => {
  // 1. Empty background returning high raw score from older/misbehaving backend
  const noPerson = normalizeSimilarityResult({
    similarity_score: 70,
    passed: true,
    threshold: 70,
    has_person: false,
    breakdown: {
      pose_alignment: 70.7,
      framing_and_angle: 68.7,
      scene_and_background: 64.9,
      overall_visual_match: 73.6,
    },
    raw_answers: {
      has_person_in_captured: { choice: "no" },
    },
  });
  assert.equal(noPerson.passed, false);
  assert.equal(noPerson.has_person, false);
  assert.equal(noPerson.gate_reason, "no_person_detected");
  assert.equal(noPerson.breakdown.pose_alignment, 0);
  assert.equal(noPerson.breakdown.framing_and_angle, 0);
  assert.equal(noPerson.breakdown.overall_visual_match, 0);
  assert.ok(noPerson.similarity_score <= 10);

  // 2. Score 72% with old 70% threshold must fail against 78%
  const belowThreshold = normalizeSimilarityResult({
    similarity_score: 72,
    passed: true,
    threshold: 70,
    breakdown: {
      pose_alignment: 75,
      framing_and_angle: 70,
      scene_and_background: 70,
      overall_visual_match: 70,
    },
  });
  assert.equal(belowThreshold.threshold, 78);
  assert.equal(belowThreshold.passed, false);

  // 3. Total >= 78% but pose_alignment < 70% must fail with pose_below_minimum
  const lowPose = normalizeSimilarityResult({
    similarity_score: 81,
    passed: true,
    threshold: 78,
    breakdown: {
      pose_alignment: 62,
      framing_and_angle: 95,
      scene_and_background: 95,
      overall_visual_match: 95,
    },
  });
  assert.equal(lowPose.passed, false);
  assert.equal(lowPose.gate_reason, "pose_below_minimum");

  // 4. UI rendering checks for new badges and coaching copy
  state.poseId = "duo-side";
  state.capturedPhoto = TINY_PNG_DATA_URL;
  state.similarityResult = noPerson;
  let html = renderResult();
  assert.match(html, /Không thấy người trong ảnh/);
  assert.match(html, /Không phát hiện thấy người trong ảnh chụp/);

  state.similarityResult = lowPose;
  html = renderResult();
  assert.match(html, /Chưa đạt tư thế chuẩn/);
  assert.match(html, /cần tối thiểu 70%/);

  state.similarityResult = null;
  state.capturedPhoto = null;
  state.poseId = null;
});

test("UI and client errors hide backend technical logs and internal model names", async (t) => {
  const originalFetch = globalThis.fetch;
  const originalBaseUrl = API_CONFIG.baseUrl;
  t.after(() => {
    globalThis.fetch = originalFetch;
    API_CONFIG.baseUrl = originalBaseUrl;
    state.isUploading = { background: false, group: false };
    state.aiValidation = { background: null, group: null };
    state.similarityLoading = false;
    state.similarityResult = null;
    state.similarityError = null;
    state.capturedPhoto = null;
    state.poseId = null;
  });

  API_CONFIG.baseUrl = "http://mock-gateway";
  for (const [status, detail] of [
    [500, { message: "[vlm] Router 500: traceback from FastAPI System-1" }],
    [502, { message: "Unable to load model qwen-3.5-9b-vision", code: "AI_BACKEND_UNAVAILABLE" }],
    [503, { message: "GPU request queue is full", code: "AI_BUSY" }],
  ]) {
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ detail }), {
        status,
        headers: { "Retry-After": "2", "Content-Type": "application/json" },
      });

    await assert.rejects(
      fetchPoseCandidates({
        backgroundImage: TINY_PNG_DATA_URL,
        peopleImage: TINY_PNG_DATA_URL,
        people: 1,
      }),
      (error) => {
        assert.equal(error.status, status);
        assert.doesNotMatch(
          error.message,
          /HTTP|Backend AI|Router|VLM|System-1|YOLO|FastAPI|Node\.js|qwen|GPU/i,
        );
        if (status === 503) assert.match(error.message, /2 giây/);
        return true;
      },
    );
  }

  // Wizard loading state should not expose SYSTEM-1
  state.wizardStep = 3;
  state.backgroundPhoto = TINY_PNG_DATA_URL;
  state.isUploading = { background: true, group: false };
  const wizardHtml = CreateSessionWizard();
  assert.doesNotMatch(wizardHtml, /SYSTEM-1|VLM|YOLO/i);

  // Result loading, scored, and fallback states should not expose SYSTEM-1, VLM, YOLO, or STAGE 3
  state.poseId = "duo-side";
  state.capturedPhoto = TINY_PNG_DATA_URL;
  state.similarityLoading = true;
  assert.doesNotMatch(renderResult(), /SYSTEM-1|VLM|YOLO|STAGE 3/i);

  state.similarityLoading = false;
  state.similarityResult = {
    similarity_score: 60,
    passed: false,
    threshold: 78,
    has_person: true,
    subject_count_match: true,
    gate_reason: "pose_below_minimum",
    breakdown: { pose_alignment: 55 },
  };
  assert.doesNotMatch(renderResult(), /SYSTEM-1|VLM|YOLO|STAGE 3/i);

  state.similarityResult = null;
  state.similarityError = "Tạm thời chưa thể chấm điểm tự động.";
  assert.doesNotMatch(renderResult(), /SYSTEM-1|VLM|YOLO|STAGE 3/i);
});
