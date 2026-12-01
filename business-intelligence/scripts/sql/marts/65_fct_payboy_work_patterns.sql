-- Payroll patterns are source evidence, NOT a verified clinical-hours denominator.
CREATE OR REPLACE VIEW `goji-bi.marts.fct_payboy_work_patterns` AS
SELECT clinician_id, source_id, run_id, _loaded_at,
  CAST(JSON_VALUE(payload, '$.effective_start') AS DATE) AS effective_start,
  CAST(JSON_VALUE(payload, '$.effective_end') AS DATE) AS effective_end,
  CAST(JSON_VALUE(payload, '$.hire_date') AS DATE) AS hire_date,
  CAST(JSON_VALUE(payload, '$.termination_date') AS DATE) AS termination_date,
  CAST(JSON_VALUE(payload, '$.schedule_based') AS BOOL) AS schedule_based,
  CAST(JSON_VALUE(payload, '$.alternating_weeks') AS BOOL) AS alternating_weeks,
  FALSE AS clinical_capacity_verified,
  payload AS work_pattern
FROM `goji-bi.stg.payboy_snapshots`
WHERE record_type = 'work_pattern';
