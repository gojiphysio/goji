"""
Post-visit thank-you over WhatsApp, with a "Leave a Google review" button.

Runs inside the daily appointment-reminders job (12:00 SGT), after the
reminders, so it needs no job, scheduler or secret of its own. Off until
REVIEW_ASK_MODE says otherwise.

WHO GETS ONE
  A patient whose visit in the last 3 days was REAL: a Plato appointment that
  isn't cancelled / void / no-show AND an invoice for that patient dated that
  day. The invoice is the proof they came: an appointment alone can be a
  no-show nobody marked. About 70% of visits are invoiced the same day; the
  rest simply wait for a later invoiced visit. Linked patients only (an
  invoice needs a patient_id).

  ONCE PER PATIENT, EVER. A Pilates regular comes twice a week; asking every
  time would be nagging. Anything 'sent' (or 'test') in marts.review_request_latest
  suppresses that patient for good. A patient is looked at once per visit
  (the ledger's visit_date), so a skip isn't retried for the same visit.

  The 3-day window is a catch-up, not a delay: yesterday's visits are the
  normal case. It covers a run that failed, and a patient skipped because
  they're also getting a 48-hour reminder in the same run (two messages from
  Goji in one minute reads as a bot), who qualifies again tomorrow.

  Before each send the WhatsApp assistant is asked (wa_agent
  /internal/review-ask, phase "check"): not under the kill switch, not before
  go-live, and not a chat a person took over, is waiting on, or paused on
  purpose (someone mid-problem shouldn't be asked for a review). No answer
  from the assistant = no send. After the send it's told (phase "sent"), so
  the message is in the chat when the patient replies.

THE TEMPLATE (goji_visit_thanks_review, en, UTILITY; submitted 4 Dec 2026)

    Hi {{1}}, thanks for coming in to see us at Goji. We hope your session
    went well.

    If you haven't already, would you mind leaving us a quick Google review?
    It really helps other families find us.

    Thanks so much!
    [Leave a Google review]  -> https://go.gojiphysio.com/wa-review

  The button is a fixed go-link, so the click is counted and the destination
  (Google's write-a-review page for Goji's listing) can change without a new
  template. {{1}} is the first name, or "there" for a patient under 18: the
  phone on a child's profile is the parent's.

  No "if you had a good experience": Google's review policy forbids asking
  only happy customers (review gating). Ask everyone, plainly.

REVIEW_ASK_MODE
  off      (default) nothing: no query, no ledger.
  dry_run  who would get one goes in the digest; ledgered 'dry_run', which
           never suppresses a real send.
  live     sends. The job's own DRY_RUN=true still wins: a dry-run job sends
           nothing on any path.
  WhatsApp test mode (WA_REMINDER_OVERRIDE_TO) applies here too: every
  thank-you goes to the tester, ledgered 'test'.
"""
from __future__ import annotations

import logging
import os
import uuid

from google.cloud import bigquery

import reminder_whatsapp as wa
from reminder_mailer import first_name

log = logging.getLogger("reminders.review_ask")

MODES = ("off", "dry_run", "live")
TEMPLATE = os.environ.get("WA_REVIEW_TEMPLATE", "goji_visit_thanks_review")
LANGUAGE = os.environ.get("WA_REVIEW_LANGUAGE", "en")
# Days back a visit still counts (see "WHO GETS ONE"). Yesterday is the norm.
LOOKBACK_DAYS = 3

TEMPLATE_BODY = (
    "Hi {{1}}, thanks for coming in to see us at Goji. We hope your session went "
    "well.\n\nIf you haven't already, would you mind leaving us a quick Google "
    "review? It really helps other families find us.\n\nThanks so much!"
)


def mode() -> str:
    m = (os.environ.get("REVIEW_ASK_MODE") or "off").strip().lower()
    return m if m in MODES else "off"


# --- pure helpers ----------------------------------------------------------

def greeting_name(name: str | None, age_band: str | None) -> str:
    """{{1}}: the first name, but "there" for a child (the parent's phone)."""
    if (age_band or "").strip().lower() == "under 18":
        return "there"
    return first_name(name)


def render_preview(greeting: str) -> str:
    return TEMPLATE_BODY.replace("{{1}}", greeting)


def build_payload(to: str, greeting: str) -> dict:
    """The URL button is static (no suffix), so it takes no parameters."""
    return {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "template",
        "template": {
            "name": TEMPLATE,
            "language": {"code": LANGUAGE},
            "components": [{"type": "body",
                            "parameters": [{"type": "text", "text": greeting}]}],
        },
    }


def ledger_entry(r: dict, status: str, *, note: str | None = None,
                 wa_message_id: str | None = None) -> dict:
    return {"patient_id": r["patient_id"], "appointment_id": r.get("appointment_id"),
            "visit_date": r["visit_date"], "status": status, "note": note,
            "wa_message_id": wa_message_id}


def dispatch(rows: list[dict], *, dry_run: bool, test_mode: bool,
             skip_phones: set[str], check, send, tell) -> dict:
    """Decide and send. Returns {"ledger", "sent", "preview"}.

    check(to) -> (ok, reason): the assistant's answer; raises if unreachable.
    send(to, greeting, ref) -> wamid; raises on failure.
    tell(to, text, wamid) -> None; best effort.

    One ledger row per patient per run. Statuses: sent | test | dry_run |
    failed | skipped_no_whatsapp | skipped_reminder | skipped_chat (the
    chat is with a person or paused on purpose; reason in note) |
    skipped_off (kill switch / not live) | skipped_no_check (assistant
    unreachable). Only 'sent' and 'test' suppress for good.
    skipped_no_whatsapp and skipped_chat settle that visit (DONE_FOR_VISIT);
    the rest are retried on the next run while the visit is in the window.
    """
    ok_status = "test" if test_mode else "sent"
    ledger: list[dict] = []
    sent: list[dict] = []
    preview: str | None = None
    seen: set[str] = set()
    for r in rows:
        to = wa.normalise_phone(r.get("phone"))
        if not to:
            ledger.append(ledger_entry(r, "skipped_no_whatsapp"))
            continue
        if to in skip_phones or to in seen:
            # A reminder (or another thank-you) went to this number this run.
            ledger.append(ledger_entry(r, "skipped_reminder"))
            continue
        seen.add(to)
        greeting = greeting_name(r.get("name"), r.get("age_band"))
        text = render_preview(greeting)
        summary = {"name": r.get("name"), "visit_date": str(r["visit_date"])}
        try:
            ok, reason = check(to)
        except Exception as e:
            log.warning("review ask for patient %s: assistant not reachable (%s)",
                        r["patient_id"], e.__class__.__name__)
            ledger.append(ledger_entry(r, "skipped_no_check"))
            continue
        if not ok:
            # The kill switch or go-live is about the assistant, not this
            # patient: try again tomorrow. A chat's own state settles this visit.
            status = "skipped_off" if reason in ("kill_switch", "not_live") else "skipped_chat"
            ledger.append(ledger_entry(r, status, note=reason or None))
            continue
        if dry_run:
            log.info("DRY RUN would send a review ask for patient %s", r["patient_id"])
            preview = preview or text
            sent.append(summary)
            ledger.append(ledger_entry(r, "dry_run"))
            continue
        try:
            wamid = send(to, greeting, r["patient_id"])
        except Exception as e:
            log.warning("review ask for patient %s failed: %s", r["patient_id"], e)
            ledger.append(ledger_entry(r, "failed", note=str(e)[:400]))
            continue
        tell(to, text, wamid)
        sent.append(summary)
        ledger.append(ledger_entry(r, ok_status, wa_message_id=wamid))
    return {"ledger": ledger, "sent": sent, "preview": preview}


# --- BigQuery --------------------------------------------------------------

# Statuses that mean "this visit was handled": the patient isn't looked at
# again until a later visit. The rest (skipped_reminder, failed,
# skipped_off, skipped_no_check, dry_run) fall through and retry.
DONE_FOR_VISIT = ("skipped_no_whatsapp", "skipped_chat")

RECIPIENTS_SQL = """
WITH live AS (
  SELECT * EXCEPT (payload)
  FROM (
    SELECT appointment_id, patient_id, appt_date, start_at, payload,
           NULLIF(TRIM(JSON_VALUE(payload, '$.handphone')), '') AS appt_phone
    FROM `{project}.stg.appointments`
    WHERE appt_date BETWEEN DATE_SUB(CURRENT_DATE('Asia/Singapore'), INTERVAL {lookback} DAY)
                        AND DATE_SUB(CURRENT_DATE('Asia/Singapore'), INTERVAL 1 DAY)
      AND patient_id IS NOT NULL AND patient_id != ''
    QUALIFY ROW_NUMBER() OVER (PARTITION BY appointment_id ORDER BY _loaded_at DESC) = 1
  )
  WHERE COALESCE(SAFE_CAST(JSON_VALUE(payload, '$.cancelled') AS INT64), 0) = 0
    AND COALESCE(SAFE_CAST(JSON_VALUE(payload, '$.void') AS INT64), 0) = 0
    AND LOWER(COALESCE(JSON_VALUE(payload, '$.status'), '')) NOT IN
        ('cancelled', 'canceled', 'no_show', 'noshow', 'no-show')
),
-- They came: an invoice (void ones are already out of stg) for them that day.
attended AS (
  SELECT l.patient_id,
         ARRAY_AGG(STRUCT(l.appointment_id, l.appt_date, l.appt_phone)
                   ORDER BY l.appt_date DESC, l.start_at DESC LIMIT 1)[OFFSET(0)] AS v
  FROM live l
  WHERE EXISTS (SELECT 1 FROM `{project}.stg.invoice_items` i
                WHERE i.patient_id = l.patient_id AND i.invoice_date = l.appt_date)
  GROUP BY l.patient_id
)
SELECT
  a.patient_id,
  a.v.appointment_id                                       AS appointment_id,
  a.v.appt_date                                            AS visit_date,
  NULLIF(TRIM(c.full_name), '')                            AS name,
  COALESCE(a.v.appt_phone, NULLIF(TRIM(c.phone), ''))      AS phone,
  d.age_band
FROM attended a
LEFT JOIN `{project}.{dataset}.dim_patient_contact` c USING (patient_id)
LEFT JOIN `{project}.{dataset}.dim_patient`         d USING (patient_id)
WHERE NOT EXISTS (
  SELECT 1 FROM `{project}.{dataset}.review_request_events` e
  WHERE e.patient_id = a.patient_id
    AND (e.status IN ('sent', 'test')
         OR (e.status IN {done} AND e.visit_date >= a.v.appt_date))
)
ORDER BY visit_date, patient_id
"""


def fetch_recipients(bq: bigquery.Client, project: str, dataset: str) -> list[dict]:
    sql = RECIPIENTS_SQL.format(project=project, dataset=dataset, lookback=LOOKBACK_DAYS,
                                done=str(DONE_FOR_VISIT))
    return [dict(r) for r in bq.query(sql).result()]


def write_ledger(bq: bigquery.Client, project: str, dataset: str,
                 entries: list[dict]) -> None:
    """Append-only, parameterised DML, as reminders' write_ledger."""
    if not entries:
        return
    values, params = [], []
    for i, e in enumerate(entries):
        values.append(f"(@e{i}, @p{i}, @a{i}, @v{i}, @s{i}, @n{i}, @w{i}, CURRENT_TIMESTAMP())")
        params += [
            bigquery.ScalarQueryParameter(f"e{i}", "STRING", str(uuid.uuid4())),
            bigquery.ScalarQueryParameter(f"p{i}", "STRING", e["patient_id"]),
            bigquery.ScalarQueryParameter(f"a{i}", "STRING", e["appointment_id"]),
            bigquery.ScalarQueryParameter(f"v{i}", "DATE", e["visit_date"]),
            bigquery.ScalarQueryParameter(f"s{i}", "STRING", e["status"]),
            bigquery.ScalarQueryParameter(f"n{i}", "STRING", e["note"]),
            bigquery.ScalarQueryParameter(f"w{i}", "STRING", e["wa_message_id"]),
        ]
    sql = (f"INSERT INTO `{project}.{dataset}.review_request_events`\n"
           "  (event_id, patient_id, appointment_id, visit_date, status, note, "
           "wa_message_id, sent_at)\nVALUES\n  " + ",\n  ".join(values))
    bq.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params)).result()


# --- transport -------------------------------------------------------------

def send(to: str, greeting: str, ref: str, *, session=None) -> str:
    return wa.post_template(build_payload(to, greeting), ref, session=session)


def _agent(body: dict, *, session=None) -> dict:
    import requests
    if not (wa.WA_AGENT_URL and wa.INTERNAL_TOKEN):
        raise RuntimeError("WA_AGENT_URL or INTERNAL_TOKEN unset")
    http = session or requests
    r = http.post(wa.WA_AGENT_URL.rstrip("/") + "/internal/review-ask", json=body,
                  headers={"X-Internal-Token": wa.INTERNAL_TOKEN}, timeout=10)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.json()


def check(to: str, *, session=None) -> tuple[bool, str]:
    """Ask the assistant. In WhatsApp test mode the tester's chat is asked."""
    out = _agent({"phone": wa.OVERRIDE_TO or to, "phase": "check"}, session=session)
    return bool(out.get("ok")), str(out.get("reason") or "")


def tell(to: str, text: str, wamid: str, *, session=None) -> None:
    try:
        _agent({"phone": wa.OVERRIDE_TO or to, "phase": "sent", "text": text,
                "wamid": wamid}, session=session)
    except Exception as e:
        log.warning("assistant not told of a review ask: %s", e)


def digest_notice(out: dict, m: str, job_dry_run: bool) -> str:
    """One paragraph for the reminders digest: who got the thank-you."""
    if out.get("error"):
        return f"Google review asks failed this run: {out['error']}"
    dry = m == "dry_run" or job_dry_run
    names = ", ".join(s["name"] or "(no name)" for s in out["sent"]) or "nobody"
    head = ("Google review asks (dry run, nothing sent) would go to: " if dry
            else "Google review asks sent to: ")
    text = head + names + "."
    if dry and out.get("preview"):
        text += "\n\nThe message reads:\n" + out["preview"]
    return text


def run(bq: bigquery.Client, project: str, dataset: str, *, job_dry_run: bool,
        skip_phones: set[str], test_email_only: bool) -> dict | None:
    """The whole pass. None when off. Never raises: a failure here must not
    cost anyone their reminder, which has already gone."""
    m = mode()
    if m == "off":
        return None
    if test_email_only:
        log.warning("review asks skipped: email test mode without a WhatsApp tester")
        return None
    dry = m == "dry_run" or job_dry_run
    try:
        rows = fetch_recipients(bq, project, dataset)
        log.info("review asks: %d patient(s) due (mode=%s, dry=%s)", len(rows), m, dry)
        out = dispatch(rows, dry_run=dry, test_mode=bool(wa.OVERRIDE_TO),
                       skip_phones=skip_phones, check=check, send=send, tell=tell)
        write_ledger(bq, project, dataset, out["ledger"])
        return out
    except Exception as e:
        log.error("review asks failed: %s", e)
        return {"ledger": [], "sent": [], "preview": None, "error": str(e)[:200]}
