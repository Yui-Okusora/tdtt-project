# Local test report for PoseXimi v17

- `npm test`: 12/12 Node API tests, 17/17 component checks, 99/99 PWA assets. Python model-contract tests passed.
- `npm run check`: syntax/import graph and lockfile checks passed.
- `npm run test:real-ai`: tests verify explicit Stage-0 POST for each photo; group count form field; fail-closed UI gating; Python System-1 payload decisions; 384px Stage-0 image size; similarity 512px and retry 128px; similarity awaiting warmup and preload load order.
- `python3 -m py_compile backend/ai/pose_pipeline_plugin.py`: passed.
- Not performed: live llama.cpp token count, actual System-1 inference, SMTP, PostgreSQL, browser camera and end-to-end Nginx/PM2 testing. The Python tests use mocked System-1 router responses, not a real inference model.
