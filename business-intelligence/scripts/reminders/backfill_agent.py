"""Tell the WhatsApp assistant about reminders sent before it was told
(owner, 3 Dec 2026): each goes into its chat at the time it was sent, and the
agent takes back chats paused by Chris's messages, as for a new reminder.
A Confirm the patient already sent after the reminder (a tap or typed) is
marked in Plato if the appointment is still to come. No message goes to anyone.

    python backfill_agent.py --since 2026-11-30            # list only
    python backfill_agent.py --since 2026-11-30 --apply    # tell the assistant

Needs WA_AGENT_URL and INTERNAL_TOKEN (Secret Manager wa-agent-internal-token)
and BigQuery read on goji-bi. Re-running is safe: the assistant keeps one line
per reminder (keyed on the WhatsApp message id).
"""
from __future__ import annotations

import argparse
import sys

from google.cloud import bigquery

import reminder_whatsapp as wa

SQL = """
SELECT
  e.appointment_id,
  e.wa_message_id,
  UNIX_SECONDS(e.sent_at)                                     AS sent_at,
  CAST(e.appt_date AS STRING)                                 AS appt_date,
  FORMAT_TIMESTAMP('%H:%M', a.start_at, 'UTC')                AS time,
  a.clinician_id,
  a.treatment_type,
  COALESCE(NULLIF(TRIM(c.full_name), ''),
           NULLIF(TRIM(JSON_VALUE(a.payload, '$.title')), '')) AS name,
  COALESCE(NULLIF(TRIM(JSON_VALUE(a.payload, '$.handphone')), ''),
           NULLIF(TRIM(c.phone), ''))                         AS phone
FROM `{project}.marts.appointment_reminder_events` e
JOIN `{project}.stg.appointments` a USING (appointment_id)
LEFT JOIN `{project}.marts.dim_patient_contact` c ON NULLIF(a.patient_id, '') = c.patient_id
WHERE e.status = 'sent' AND e.channel IN ('whatsapp', 'both')
  AND e.wa_message_id IS NOT NULL
  AND e.sent_at >= TIMESTAMP(@since, 'Asia/Singapore')
ORDER BY e.sent_at
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="first send date, SGT (YYYY-MM-DD)")
    ap.add_argument("--project", default="goji-bi")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    if a.apply and not (wa.WA_AGENT_URL and wa.INTERNAL_TOKEN):
        print("WA_AGENT_URL and INTERNAL_TOKEN are needed with --apply", file=sys.stderr)
        return 1
    bq = bigquery.Client(project=a.project)
    job = bq.query(SQL.format(project=a.project), job_config=bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("since", "STRING", a.since)]))
    rows = [dict(r) for r in job.result()]
    told = resumed = unanswered = 0
    for r in rows:
        to = wa.normalise_phone(r["phone"])
        params = wa.template_params(r, r["appt_date"])
        if not to:
            print(f"{r['appointment_id']}: no WhatsApp number now, skipped")
            continue
        if not a.apply:
            print(f"{r['appointment_id']}: {params[2]} -> chat ...{to[-4:]}")
            continue
        res = wa.tell_agent(to, params, r["appointment_id"], r["wa_message_id"],
                            r["appt_date"], sent_at=float(r["sent_at"]), backfill=True)
        if res is None:
            print(f"{r['appointment_id']}: NOT told (see log)")
            continue
        told += 1
        resumed += bool(res.get("resumed"))
        unanswered += bool(res.get("unanswered"))
        print(f"{r['appointment_id']}: chat #{res.get('code')} mode={res.get('mode')}"
              f"{' RESUMED' if res.get('resumed') else ''}"
              f"{' CONFIRMED (earlier Confirm counted)' if res.get('confirmed') else ''}"
              f"{' (last message unanswered)' if res.get('unanswered') else ''}")
    print(f"{len(rows)} reminder(s); told {told}, resumed {resumed}, "
          f"{unanswered} with an unanswered last message"
          + ("" if a.apply else " (list only: --apply to tell the assistant)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
