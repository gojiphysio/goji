CREATE SCHEMA IF NOT EXISTS `goji-bi.raw_payboy`
OPTIONS(location='asia-southeast1');

CREATE TABLE IF NOT EXISTS `goji-bi.raw_payboy.snapshots_raw` (
  _loaded_at TIMESTAMP NOT NULL,
  run_id STRING NOT NULL,
  record_type STRING NOT NULL,
  clinician_id STRING,
  source_id STRING NOT NULL,
  coverage_start DATE NOT NULL,
  coverage_end DATE NOT NULL,
  payload JSON NOT NULL
)
PARTITION BY DATE(_loaded_at)
CLUSTER BY record_type, clinician_id;
