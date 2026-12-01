-- Whole snapshots, including a manifest when no approved leave remains.
-- A cancelled/deleted application must not survive through per-record dedupe.
CREATE OR REPLACE VIEW `goji-bi.stg.payboy_snapshots` AS
WITH latest AS (
  SELECT run_id FROM `goji-bi.raw_payboy.snapshots_raw`
  WHERE record_type = 'manifest'
  QUALIFY ROW_NUMBER() OVER (ORDER BY _loaded_at DESC, run_id DESC) = 1
)
SELECT r.* FROM `goji-bi.raw_payboy.snapshots_raw` r
JOIN latest USING (run_id);
