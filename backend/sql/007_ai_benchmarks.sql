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
