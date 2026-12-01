CREATE OR REPLACE VIEW `goji-bi.marts.fct_payboy_leave` AS
SELECT clinician_id, source_id, run_id, _loaded_at, coverage_start, coverage_end,
  CAST(JSON_VALUE(payload, '$.start_date') AS DATE) AS start_date,
  CAST(JSON_VALUE(payload, '$.end_date') AS DATE) AS end_date,
  JSON_VALUE(payload, '$.day_part') AS day_part,
  CAST(JSON_VALUE(payload, '$.amount_days') AS FLOAT64) AS charged_leave_days,
  CAST(JSON_VALUE(payload, '$.reported_days_within_range') AS FLOAT64) AS reported_days_within_range,
  JSON_VALUE(payload, '$.approval_state') AS approval_state
FROM `goji-bi.stg.payboy_snapshots`
WHERE record_type = 'leave';
