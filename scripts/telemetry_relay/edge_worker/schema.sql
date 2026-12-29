-- EprjPhys Zero-PII Telemetry D1 Schema
-- Run once in Cloudflare Dashboard -> Storage & Databases -> D1 -> <database> -> Console

CREATE TABLE IF NOT EXISTS telemetry_batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  received_at TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'unknown',
  app_version TEXT NOT NULL DEFAULT '',
  distinct_id TEXT NOT NULL DEFAULT '',
  install_fp TEXT NOT NULL DEFAULT '',
  event_count INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_telemetry_batches_received_at
  ON telemetry_batches (received_at DESC);

CREATE INDEX IF NOT EXISTS idx_telemetry_batches_identity
  ON telemetry_batches (distinct_id, install_fp);
