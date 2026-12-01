-- Always returns one row, including before the first successful load.
CREATE OR REPLACE VIEW `goji-bi.marts.fct_payboy_sync_status` AS
SELECT m._loaded_at AS last_success_at, m.run_id, m.coverage_start, m.coverage_end,
  CAST(JSON_VALUE(m.payload, '$.leave_count') AS INT64) AS leave_count,
  CAST(JSON_VALUE(m.payload, '$.pattern_count') AS INT64) AS pattern_count,
  CAST(JSON_VALUE(m.payload, '$.clinician_count') AS INT64) AS clinician_count,
  m._loaded_at IS NULL OR TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), m._loaded_at, HOUR) > 192 AS is_stale,
  FALSE AS clinical_capacity_verified
FROM (SELECT 1) AS singleton
LEFT JOIN `goji-bi.stg.payboy_snapshots` m ON m.record_type = 'manifest';
