-- marts.review_request_events
--
-- Send ledger for the post-visit thank-you with the Google review button
-- (scripts/reminders/review_ask.py, inside the daily appointment-reminders
-- job). One row appended per patient per run they were looked at. Append-only.
--
-- KEYED ON patient_id, not appointment_id: the thank-you goes ONCE PER
-- PATIENT, EVER (a Pilates regular comes twice a week). 'sent' or 'test'
-- suppresses that patient for good. visit_date is the visit the row is about:
-- 'skipped_no_whatsapp' and 'skipped_chat' settle that visit, so the patient
-- is looked at again only after a later visit; every other status is retried
-- on the next run while the visit is still inside the 3-day window.
--
-- PII boundary: no name / phone / email, same as every other event log.
-- `note` is a WhatsApp error or the assistant's reason (a chat mode), never
-- an address or number.
--
-- status values:
--   'sent'                Meta accepted the template (not "delivered").
--   'test'                WhatsApp test mode: it went to the tester.
--   'dry_run'             REVIEW_ASK_MODE=dry_run or the job's DRY_RUN.
--   'failed'              the send raised; note has the error.
--   'skipped_no_whatsapp' no usable mobile on the appointment or profile.
--   'skipped_reminder'    the number got a 48-hour reminder in the same run.
--   'skipped_chat'        the assistant said no: the chat is with a person,
--                         waiting on one, or paused on purpose (note = why).
--   'skipped_off'         the assistant's kill switch, or not live yet.
--   'skipped_no_check'    the assistant didn't answer: no answer, no send.

CREATE TABLE IF NOT EXISTS `goji-bi.marts.review_request_events` (
  event_id       STRING    NOT NULL OPTIONS(description="UUID for this event row"),
  patient_id     STRING    NOT NULL OPTIONS(description="Plato patient id"),
  appointment_id STRING    OPTIONS(description="The visit's Plato appointment id"),
  visit_date     DATE      NOT NULL OPTIONS(description="Clinic-local date of the visit this row is about"),
  status         STRING    NOT NULL OPTIONS(description="sent | test | dry_run | failed | skipped_*"),
  note           STRING    OPTIONS(description="WhatsApp error or the assistant's reason. Never PII"),
  wa_message_id  STRING    OPTIONS(description="wamid when Meta accepted it"),
  sent_at        TIMESTAMP NOT NULL OPTIONS(description="When the job attempted it")
);
