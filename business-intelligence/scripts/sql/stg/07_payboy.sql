-- Whole snapshots, including a manifest when no approved leave remains.
-- A cancelled/deleted application must not survive through per-record dedupe.
CREATE OR REPLACE VIEW `goji-bi.stg.payboy_snapshots` AS
WITH latest AS (
  SELECT run_id FROM `goji-bi.raw_payboy.snapshots_raw`
  WHERE record_type = 'manifest'
    AND JSON_TYPE(payload) = 'object'
    AND JSON_VALUE(payload, '$.leave_count') IS NOT NULL
    AND JSON_VALUE(payload, '$.pattern_count') IS NOT NULL
    AND JSON_VALUE(payload, '$.clinician_count') IS NOT NULL
  QUALIFY ROW_NUMBER() OVER (ORDER BY _loaded_at DESC, run_id DESC) = 1
)
SELECT r.* FROM `goji-bi.raw_payboy.snapshots_raw` r
JOIN latest USING (run_id);
