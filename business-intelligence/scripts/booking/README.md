# goji-booking

The website's direct-to-Plato booking backend (Cloud Run, `booking.gojiphysio.com`).
Powers the `/book` page on the site: real 30-min availability + appointment
creation, with the Plato key held server-side.

## Why this exists
Plato's own online-booking form is generic and hourly-only. This service lets the
on-brand website form create appointments directly, at 30-min granularity, with
the clinic's real rules — see the plan/validation notes in the repo.

## Endpoints (public, CORS-limited to www.gojiphysio.com)
- `GET /api/availability?service=&date=&clinician=&home=` → `{times, by_clinician, clinicians}`
- `GET /api/availability-summary?service=&month=YYYY-MM&clinician=&focus=&home=` →
  `{available: [dates]}` — which dates in the month have any slot (the website
  calendar's shading + first-free-date auto-pick). One Plato appointments fetch
  covers the month; cached ~5 min (`AVAIL_SUMMARY_CACHE_TTL`).
- `POST /api/book` → `{ok, reference}` (409 if the slot was just taken; 429
  `rate_limited` past 10 bookings per phone or email/day (`BOOKINGS_PER_CONTACT_DAY`;
  WhatsApp bookings count toward it but `/internal/book` is never capped), in-memory since we run
  one instance; no per-IP limit, since SG mobile carriers share IPs and Turnstile
  stops scripts; names/notes with markup are
  refused as `validation`. Added after a scanner booked twice on 2026-11-12).
  Before any Plato call it also runs the **bot check** (below); a fail is
  `400 bot_check`, logged as `book_error` with detail `bot_<reason>`
- `POST /api/track` → funnel event (fire-and-forget) → `marts.booking_funnel_events`
  (stages must be in `VALID_STAGES` in `app.py` — unknown stages are dropped;
  keep the website's `FunnelStage` type in `src/lib/booking.ts` in sync)
- `POST /internal/refresh-snapshot` → re-pages the bookable window into the
  availability snapshot (below). Hit by Cloud Scheduler every 5 min; public but
  self-throttled to one Plato crawl per `SNAPSHOT_MIN_INTERVAL` (240s).
- `POST /internal/book` → booking on behalf of the WhatsApp assistant
  (`X-Internal-Token`; see **WhatsApp assistant** below).
- `POST /internal/reschedule` → the WhatsApp assistant moves a patient's
  existing appointment (same token; see **WhatsApp assistant** below).
- `POST /internal/cancel` → the WhatsApp assistant cancels a patient's
  existing appointment with 24h+ notice (same token; see below).
- `GET /healthcheck` → liveness only ("is the container up"). Never touches Plato.
- `GET /healthcheck/deep` → **readiness**: derives real availability for the next
  14 days. `200 {"ok":true,...}` = a visitor can book; `503` = they can't, with
  `reason` = `derivation_failed` (Plato/derivation threw), `no_bookable_dates`
  (ran clean, empty calendar) or `snapshot_stale` (the 5-min refresh has
  stopped; clicks are back on live Plato reads). Result cached 60s so probing it can't eat Plato's
  budget. This is what the uptime check watches — plain `/healthcheck` stayed
  green through the 2026-09-01 outage, which is why it exists.

## Bot check on `/api/book`
The limits cap how much a bot can book; the bot check stops it booking at all.
`_bot_reason()` in `app.py`, cheapest first:
- **Honeypot** `company_url`: a hidden field on the form. Filled = script.
- **Fill time** `elapsed_ms` < `BOOK_MIN_FILL_MS` (3000) = script. Client-reported,
  so it only stops naive bots; a missing value is let through (old open tabs).
- **Cloudflare Turnstile** (free): when `TURNSTILE_SECRET` is set, the form's
  token is required and verified with Cloudflare. This is the only layer a direct
  API caller can't fake. If Cloudflare is unreachable the booking goes through
  (an outage there must not close the form; the limits still apply).

**Turning Turnstile on.** The widget's site key is public and lives in
`marketing/website/src/lib/booking.ts`, so the live form shows the widget once
that build ships. The backend only enforces it once `TURNSTILE_SECRET` is
mounted. The order matters: the site goes live with the widget first, or every
booking is refused.
1. `printf '%s' '<secret key>' | gcloud secrets create turnstile-secret --data-file=- --project goji-bi`
   then `gcloud secrets add-iam-policy-binding turnstile-secret --project goji-bi
   --member serviceAccount:dashboard-sa@goji-bi.iam.gserviceaccount.com
   --role roles/secretmanager.secretAccessor`.
2. Once the site with the widget is live, add `,TURNSTILE_SECRET=turnstile-secret:latest`
   to `--set-secrets` in **both** `deploy.sh` and `.github/workflows/deploy-booking.yml`
   and merge. Don't set it by hand on the service: the next deploy's flags drop it.
3. Check the funnel for `book_error` / `bot_captcha_*` the next day.
Widget settings (hostnames, mode) are in the Cloudflare dashboard → Turnstile.
To rotate the secret, add a new version of `turnstile-secret` and redeploy.

## WhatsApp assistant (`/internal/book`, `/internal/reschedule` + booking-confirmed callback)
The assistant (`goji-wa-agent`, its own Cloud Run service, `scripts/wa_agent/`)
books through `POST /internal/book`, the same `create_booking` as `/api/book`.
- **Auth:** header `X-Internal-Token` must equal `INTERNAL_TOKEN` (Secret Manager
  `wa-agent-internal-token`, shared with the assistant). Unset → `404` (the route
  doesn't exist); wrong/missing → `403`.
- **Body:** `{service, date: "YYYY-MM-DD", time: "HH:MM", format: "clinic"|"home",
  name, phone, email?, clinician_id?, physio_focus?, variant?, address? (home),
  notes?, session_id?, source: "whatsapp", dry_run: bool}`. `source` other than
  `whatsapp` and a non-boolean `dry_run` (e.g. `"false"`) are `400 invalid`.
- **Differs from `/api/book`:** no bot check (honeypot/fill time/Turnstile; the
  token replaces it); **email optional** (owner decision: WhatsApp bookings
  needn't give one; the website still must). No email → Plato gets no address and
  `connect:false` (no portal invite), no customer email; the admin email still
  goes, marked "Booked via WhatsApp assistant". The Plato note says "Booked via
  WhatsApp assistant." The per-contact daily limit is shared with the website.
- **Response:** `200 {ok, reference, clinician_name, service, date, time, dry_run}`;
  errors `{ok:false, error, code}`: `400`, `409 slot_taken`, `429 rate_limited`,
  `502 plato_error`.
- **`dry_run: true`** runs every check, the limit and the locked fresh
  availability re-check (so the clinician is really chosen), then stops before
  the Plato write: `reference` is `DRYRUN-XXXXXX`, no emails, no funnel row, no
  callback, doesn't count toward the limit. Use it to test the flow against the
  live calendar without touching it.
- **Funnel:** real bookings log `confirmed` (detail `whatsapp`) and failures
  `book_error` (detail `whatsapp_<code>`) under a `wa-` session id (hashed
  phone + day, or the body's `session_id`). These have no `page_view`, so the
  dashboard's website funnel should filter `session_id LIKE 'wa-%'` out.
- **Callback:** after every real booking (website or WhatsApp; never a dry run),
  if `WA_AGENT_URL` and `INTERNAL_TOKEN` are set, a background thread POSTs
  `{phone, reference, service, date, time, clinician_name, source: "web"|"whatsapp"}`
  to `{WA_AGENT_URL}/internal/booking-confirmed` with `X-Internal-Token` (5s
  timeout; failures are logged and dropped). The assistant matches the phone to
  a chat and acknowledges the booking there. `WA_AGENT_URL` is the repo variable
  `vars.WA_AGENT_URL`; empty disables it.
- **Rules:** any new booking entry point calls `_notify_wa_agent` after success;
  a dry run must never reach `_create_appointments` (`test_internal_book.py`
  runs one against a Plato stub that fails on any write; `test_reschedule.py`
  does the same for moves).
- **Moving a booking:** `POST /internal/reschedule` (same token) moves an
  existing appointment, same clinician and service; a real move also fires the
  callback above. Full contract under **`POST /internal/reschedule`** below.
- **Cancelling a booking:** `POST /internal/cancel` (same token). Contract
  under **`POST /internal/cancel`** below; `test_cancel.py` checks a dry run
  never deletes.

**Setup (once, before this deploys):** the deploy mounts the secret
unconditionally, so a missing secret fails the deploy.
```bash
openssl rand -hex 32 | tr -d '\n' | gcloud secrets create wa-agent-internal-token --data-file=- --project goji-bi
gcloud secrets add-iam-policy-binding wa-agent-internal-token --project goji-bi \
  --member serviceAccount:dashboard-sa@goji-bi.iam.gserviceaccount.com \
  --role roles/secretmanager.secretAccessor
```
Then set the repo variable `WA_AGENT_URL` to the assistant's Cloud Run URL.

## Patient contacts kept current (`/plato/webhook/<token>`)
The WhatsApp assistant recognises a chat by its number in
`marts.dim_patient_contact`. The nightly `plato-patients-ingest` rebuild alone
left a patient created today a stranger until tomorrow (24 Nov 2026), so
everywhere a patient is created or changed now updates that one table at once
(`patient_contacts.py`, a `MERGE` per patient):

- **Staff in Plato:** Plato's webhook (`patient:upsert`, `patient:merge`). A
  delivery only names patient ids; we read each one back from Plato with our
  key: `bulk` (the booking form keeps priority), no retries, at most
  `PLATO_WEBHOOK_READS_PER_MIN` (4) a minute so the availability snapshot,
  which pages Plato from the same share, is never starved.
- **Everything the webhook misses:** each snapshot refresh (5 min) reads
  `/patient?modified_since=<last pass>` (one bulk request, no retries) and
  writes what changed (`patient_contacts.catch_up`). The webhook fires only
  for staff who logged in to Plato after it was activated, and never for
  patients filling in Plato's registration form (`created_by: terminal`):
  on 25 Nov 2026 it missed all 6 new or edited patients.
- **goji-booking itself:** Plato sends no webhook for API writes, so
  `/internal/book` writes the patient it creates before it answers. The wait
  is capped at 5s (the assistant gives up on a booking after 30s) and never
  fails the booking. Website bookings create no patient (staff register them
  in Plato, which fires the webhook). The new patient's number goes in
  `telephone`: Plato drops `handphone` (an appointment field) from a patient.
- **The nightly rebuild is the repair and the check.** Plato doesn't store or
  replay webhook events and drops a webhook after 5 failed deliveries in a
  day, so the rebuild stays, and first logs `PATIENT_CONTACT_DRIFT` for any
  patient the writers above missed. `setup_monitoring.sh` emails on it.
- **Answer fast, always 200.** Plato waits 3s. The route answers 200 to
  anything with the right token and waits at most `PLATO_WEBHOOK_WAIT` (2s)
  for its work; Cloud Run only gives us CPU during a request, so slower work
  finishes on the next request (the 5-minute snapshot refresh).
- **The URL token** is derived from `INTERNAL_TOKEN`
  (`patient_contacts.webhook_token`), so there is no second secret. Rotating
  `wa-agent-internal-token` changes the URL: register again.
- **Activation is automatic:** Plato posts a `webhook:token` event on
  registration and the route calls `POST webhook/activate` with it. People
  logged in to Plato must log out and in again before their actions fire it.
- **Field rules match the nightly job** (`test_patient_contacts.py` checks):
  change name/phone/email extraction in both places.

**Register (once, and after a token rotation or if Plato drops it):**
```bash
KEY=$(gcloud secrets versions access latest --secret=plato-api-key --project goji-bi)
TOK=$(gcloud secrets versions access latest --secret=wa-agent-internal-token --project goji-bi)
URL_TOKEN=$(printf 'plato-webhook' | openssl dgst -sha256 -hmac "$TOK" | awk '{print $NF}' | cut -c1-32)
curl -sS -X POST https://clinic.platomedical.com/api/gojihealth/webhook \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d "{\"url\": \"https://booking.gojiphysio.com/plato/webhook/$URL_TOKEN\",
       \"events\": [\"patient:upsert\", \"patient:merge\"],
       \"notification_email\": \"hello@gojiphysio.com\"}"
# Check: the logs show "plato webhook activated", and
curl -sS https://clinic.platomedical.com/api/gojihealth/webhook -H "Authorization: Bearer $KEY"
```
Plato allows 5 webhooks per database: add events to this one rather than
registering another URL.

## Confirmation email (`confirmations.py`)
One email per appointment, however it was booked (website, WhatsApp assistant,
staff in Plato), decided with the clinic on 25 Nov 2026. It carries the
details, Plato's Confirm Appointment link (built from the appointment id:
`appointment_confirm/<base64 db>/<id>`), the clinic address or the home-visit
note, the $50 policy, the tracked `confirm-wa` WhatsApp link, Plato's
registration form on a **first visit only**, and a calendar invite.

- **Triggers.** `/api/book` and `/internal/book` call it after the Plato write;
  `/internal/reschedule` sends the "moved" email (Plato sends no webhook for
  our own API writes). Staff bookings and moves arrive on the Plato webhook
  (`appointment:upsert`, read back from Plato, at most
  `CONFIRMATIONS_READS_PER_MIN` a minute) and, as the safety net, the sweep
  that rides the 5-minute snapshot tick and reads `stg.appointments` (15-minute
  ingestion). Deletes send nothing (clinic decision).
- **Once only.** `marts.appointment_confirmation_events` is the ledger: same
  start time = nothing, new start time = "moved" with the invite's SEQUENCE + 1
  (same UID `<appointment id>@gojiphysio.com`, so the calendar entry moves).
- **Calendar invite.** `METHOD:REQUEST` inline plus an `.ics` attachment, clinic
  wall clock with `TZID=Asia/Singapore`, no alarm, `RSVP=FALSE` (the clinic
  wants the entry in the patient's calendar and no calendar notifications).
- **Registration form: new patients only.** A patient with no Plato profile
  (none on the appointment, none matching the phone or email) gets Plato's
  pre-registration form, which needs no login and creates the profile. A
  patient with a profile is never asked: the clinic fixes gaps in an
  existing profile in person (26 Nov 2026; Plato's update form for existing
  profiles needs a login with a one-time code). Every message carries one
  stable link, `booking.gojiphysio.com/form/<appointment id>.<signature>`
  (`formlink.py`, signed with the internal token). Tapping it runs
  `form_destination`: the pre-registration form while the appointment has
  no profile, a "you're all set" page once it has one. WhatsApp's URL
  buttons take one variable at the end of a fixed URL, which is why the link
  is ours and not Plato's. The 48-hour reminder asks on the same rule.
- **WhatsApp.** A patient who owes the form gets
  `goji_appointment_confirmed_form` (adds a "Registration form" button) once
  Meta approves it and the agent's `WA_AGENT_CONFIRM_FORM_TEMPLATE` is set;
  the callback carries `form_token`. The same switch starts the WhatsApp confirmation: the
  booking-confirmed callback to the assistant carries `send_template: true`
  only in live mode. Front-desk bookings, which no other path tells the
  assistant about, are handed to it from here (`notify_whatsapp`), so a
  patient with no email still gets a confirmation. Moves by staff are email
  only. The ledger's `channel` says what went out.
- **Modes** (`CONFIRMATIONS_MODE`, repo variables read by deploy-booking.yml):
  `off` (default) = the old `mailer.send_customer_booking_email` only; `test` =
  the new email for every appointment goes to `CONFIRMATIONS_TEST_TO`, patients
  keep the old one; `live` = patients get the new one, the old one stops.
  `CONFIRMATIONS_SINCE` (`YYYY-MM-DDTHH:MM`, clinic time) is the creation
  cutoff for the webhook and sweep: unset, they send nothing, so switching on
  never mails the existing diary. The `ZZ` test patient only ever mails the test
  inbox.

**Go-live checklist**
0. After the merge, run `plato-patients-ingest` once (it adds
   `dim_patient.consent_signed_at`). Until it has, the registration-form
   lookup fails safe: no form is offered.
1. Repo variables `CONFIRMATIONS_MODE=test`, `CONFIRMATIONS_TEST_TO=<inbox>`,
   `CONFIRMATIONS_SINCE=<now>`; redeploy.
2. Add `appointment:upsert` to the Plato webhook. Plato has no update call:
   `GET webhook` for its id, `DELETE webhook/{id}`, then register the same URL
   with `["patient:upsert", "patient:merge", "appointment:upsert"]` (the
   register command above). Activation is automatic; staff log out and in.
3. Gmail filter on hello@: invitation replies (`Accepted:` / `Declined:` /
   `Tentative:` with an invite) skip the inbox.
4. On the ZZ test patient: a staff booking, a move, a website booking. Check the
   test inbox (invite added, Confirm link works, form on a first visit) and
   what a Confirm click shows in Plato.
5. Go-live, all on one day: `CONFIRMATIONS_MODE=live`,
   `CONFIRMATIONS_SINCE=<go-live time>`; staff stop sending Plato's
   confirmation by hand; Plato's automatic 48-hour reminder off and the
   `appointment-reminders` job unpaused with `DRY_RUN=false` (never both).

## Monitoring
`setup_monitoring.sh` (re-runnable) provisions a Cloud Monitoring uptime check on
`/healthcheck/deep` every 5 min plus an alert policy emailing
`hello@gojiphysio.com` when more than one probe region fails for 5 minutes.
Runbook for what to do when it fires: `DIAGNOSIS.md`.

## Plato's rate limit — the thing that keeps breaking us
Plato caps at **20 requests/min per API key**, clinic-wide across availability,
summaries and booking writes. `plato.py` paces itself with a sliding window
(`PLATO_RATE_PER_MIN`, default 18 — never more in any 60s) instead of discovering
the cap via 429s — one 429 costs 7s of retry backoff and still surfaces as a 502
on the form.
Three rules follow from that budget:
- **Never hand a Plato response straight to code that assumes a shape, and never
  cache one you haven't validated.** On 2026-09-01 Plato changed
  `onlineapptbooking/list` from returning the config object to returning a list
  of them, unannounced, and took `/book` down for ~9 hours.
  `_normalise_booking_config()` now accepts both shapes (preferring the `active`
  entry), only something carrying `calendars` is cached, and a failed refresh
  serves the last known-good copy. See `DIAGNOSIS.md`.
- **Fetch the config before the appointments.** The config is one cached call;
  appointments are paginated. Failing after the crawl wastes the budget on a
  request that was never going to succeed.
- **Range fetches cache far longer than single days** (`PLATO_APPTS_RANGE_TTL`,
  5 min vs 20s). A month is ~25 pages; without this, every focus/clinician
  variant of the same month re-pages it.
- **Month paging is bulk work, and interactive calls come first.** It may only use
  the window minus `PLATO_BULK_RESERVE`, is time-boxed (`PLATO_BULK_BUDGET`) and
  resumable (`503 loading`, the browser retries), so a date click never waits on
  it. A day inside a fresh cached month needs no Plato call at all, but the
  booking re-check always passes `fresh=True`. Any new caller that *writes* off a
  read must do the same.
- **The key is shared, so our limiter is not the whole story.** The ingestion
  jobs (`plato-appointments` every 15 min, `plato-invoices` every 30 min, 08-20
  SGT) page Plato on the same key; every 429 in Sep-Oct 2026 landed at :02-:04
  or :32-:34 while they ran, and running out of budget caused all 40 of the
  form's "couldn't load times" errors in Oct 2026. So `get()` feeds Plato's `x-ratelimit-remaining`
  to the limiter (bulk paging stands down at the reserve), a failed day is
  answered from a cached month up to `PLATO_DAY_STALE_AGE` old, and an
  out-of-budget day returns `503 {"error":"loading","retry_after":N}`, which the
  form waits out (up to 30s) instead of showing an error.
- **Visitors read a snapshot, not Plato.** Every 5 min Cloud Scheduler calls
  `/internal/refresh-snapshot`, which pages today..+60 days (~25 pages, bulk
  share) into memory. Date clicks and month shading read it with no Plato call,
  so the shared key running dry can only make times up to ~5 min stale. The
  booking re-check still reads the day live (`fresh=True`), a day we just booked
  on reads live until the next refresh, and past `PLATO_SNAPSHOT_MAX_AGE` (15
  min) everything falls back to the live path above. The scheduler tick also
  keeps the single instance warm. Schedule (once, off the ingest jobs' minutes):
  ```bash
  gcloud scheduler jobs create http booking-snapshot-refresh \
    --location asia-southeast1 --schedule "3-58/5 * * * *" \
    --time-zone "Asia/Singapore" --http-method POST \
    --uri "https://booking.gojiphysio.com/internal/refresh-snapshot" \
    --attempt-deadline 300s
  ```
- **`--max-instances=1` is load-bearing** for the limiter, not just the booking
  locks. Raising it multiplies our request rate by the instance count.

## How availability works (`availability.py`)
Derived, NOT taken from Plato's hourly `onlineapptbooking/slots` (locked to 60m).
For each clinician's `onlineapptbooking/list` rule (hours, days off, restricted
blocks) minus their real `GET /appointment` bookings (paginated), we emit free
**30-min** starts where `[t, t+duration]` is clear. The single-day appointment
fetch retrieves all recurring entries that Plato returns (we do not expand
recurrence rules locally; a future Plato API improvement could pre-expand these).
Rules layered on top (`config.py`):
- Cheryl 09:00–17:00 Mon–Fri; Kristy/Claire follow their calendars.
- Clinic-wide `-all-` blocks apply to everyone.
- Lead time follows Plato's `min_days` (1 day ahead — no same-day). The WhatsApp
  assistant alone sees today's slots: `same_day=1` on either availability route,
  with `X-Internal-Token` (403 without it), from `SAME_DAY_LEAD_MINUTES` (2 h) after
  now; `/internal/book` takes a same-day slot at least `SAME_DAY_BOOK_LEAD_MINUTES`
  (90 min) away, so a pick inside the assistant's 30-min confirm window still books.
- **Booking window capped at `MAX_ADVANCE_DAYS` (60 days)** — enforced both in
  availability and as an explicit `too_far` guard in `create_booking`; the site
  calendar can't select past it either.
- `CLINICIAN_AVAILABLE_FROM` (`config.py`): a clinician is not offered for any
  service before their start date — for a new starter whose Plato calendar is
  live early (Camille: 2026-11-01). Delete the entry once the date has passed.
- Home visits: **Cheryl only**, ±30-min travel padding. A home-visit slot is
  offered only if both 30-min travel blocks are free and fit inside Cheryl's
  working hours (so her first home visit is 09:30 and the travel back ends by
  17:00). A same-day lead time counts from the travel-before start. This sits **above** the
  physio sub-type and service rosters: Cheryl takes home visits for every
  sub-type, including Women's Health, which she doesn't do in-clinic. (Before
  this, the two rules intersected to nobody and Women's Health home visits
  showed an empty calendar.)
- One-off extra days (`CLINICIAN_EXTRA_DAYS`): open a clinician on a date their
  Plato rule keeps closed, with set hours; the all-day "Working from …" note block
  on that date is ignored, real bookings still block. Remove entries once past.
- **One shared reformer** (Camille's Private Pilates, Claire's Clinical Pilates).
  Plato has no resource model, so while any appointment, on any calendar, carries
  Space Requirement `code_Left` = `REFORMER_CODE` (`YS06`, "Reformer needed";
  collected under `REFORMER_KEY` in `availability.py`), the `REFORMER_CLINICIANS`
  (Camille, Claire) are not offered online for **any** service (pilates, physio,
  S&C): any of their sessions could need it. Cheryl and Kristy are unaffected.
  Online Clinical/Private Pilates bookings are stamped with the tag so they block
  the other. Bookings made straight in Plato are not checked on entry but do
  block online slots once tagged. `QWGT` ("Reformer 1/2 session") is ignored.

## How booking works (`booking.py`)
Plato does **not** reject conflicts, so `create_booking` re-derives availability
for the exact slot inside a **per-clinician lock**, then `POST /appointment`
(`connect:true` fires Plato's own customer confirmation). Home visit = 3
appointments (travel/visit/travel), all-or-nothing.

When the patient picks **"Earliest available"** (no explicit clinician — the
default for a new patient), auto-assignment walks `FIRST_AVAILABLE_PRIORITY` in
`config.py` (**Kristy → Claire → Cheryl**) and takes the first clinician who is
free at that slot and offers the chosen sub-type. Availability still decides who
*can* take it; the order only breaks ties — and it keeps Cheryl's diary open for
the work only she covers (scoliosis, home visits). Then `mailer.py` sends two
best-effort emails — the clinic heads-up (hello@) **and** our own on-brand
confirmation to the customer (so it's guaranteed even if Plato's template isn't
sending) — and a `confirmed` funnel event is logged.

> Both emails need the `gmail-app-password` secret (`GMAIL_APP_PASSWORD`); without
> it `mailer.py` logs and skips. The customer still gets Plato's confirmation via
> `connect:true`. If that duplicates our email in practice, drop one after a live
> test (either set `connect:false` or remove `send_customer_booking_email`).

### `POST /internal/patient-tag` (WhatsApp assistant)
Same token as `/internal/book`. Body `{patient_id, tag, dry_run?}`; only tags in
`ALLOWED_PATIENT_TAGS` ("Late change waiver used"). Reads the patient's
current tags and PUTs them back with the new one (Plato replaces the tag list
as a whole). `dry_run` reads but doesn't write. **Verify once on a test patient
in Plato before go-live** that the tag payload shape is accepted and existing
tags survive.

### `POST /internal/reschedule` (WhatsApp assistant)
Moves one existing appointment to a new date/time, keeping the clinician, the
service and the length (no clinician change in this version).
`reschedule_appointment` in `booking.py`; same token rules as `/internal/book`
(unset `INTERNAL_TOKEN` → `404`, wrong/missing → `403`).
- **Body:** `{phone, patient_id?, old_date: "YYYY-MM-DD", old_time: "HH:MM",
  new_date, new_time, dry_run: bool}` (SGT wall clock). Non-boolean `dry_run`,
  bad dates/times, a past `new_date`, or the same slot → `400 invalid`;
  `new_date` past `MAX_ADVANCE_DAYS` → `400 too_far`.
- **Finding the original:** Plato's appointments on `old_date`, read fresh,
  skipping leave/unavailable entries and cancelled / void / no-show ones (same
  rule as the BI marts), whose start is `old_time` and that belong to the
  patient. With `patient_id`: an appointment linked to a patient must be linked
  to that one, and an unlinked one (website/WhatsApp bookings carry the phone
  inline, no patient link) matches on the last 8 digits of `handphone`. Without
  `patient_id`, the phone decides. None → `404 not_found`; more than one →
  `409 ambiguous`.
- **Policy:** the original starting less than `RESCHEDULE_MIN_NOTICE_HOURS`
  (24) from now → `409 late_change` (the assistant hands it to staff, who apply
  the cancellation policy). Appointments it can't move alone → `409
  unsupported`: home visits (three Plato appointments: travel / visit /
  travel), and anything whose calendar isn't a known clinician or whose type +
  length isn't a website service (`_service_for`: Physiotherapy and Mummy &
  Baby share a type, so length decides; physio variants keep their length).
- **New slot:** `derive_availability(..., clinician_id=…, fresh=True)` inside
  the clinician's lock, like `create_booking`, with the appointment itself
  hidden from the read so a same-day move that overlaps its own current slot
  (10:00 → 10:30) isn't a clash. Not free (booked, outside online hours, day
  off, inside `min_days`) → `409 slot_taken`.
- **Write:** `PUT /appointment/{id}` (partial update) with only `starttime`,
  `endtime` and, when the appointment has a `description`, the old text plus
  `Moved via WhatsApp assistant from <old_date> <old_time>.` Patient link,
  title, type, calendar and contact are not sent, so they stay.
  `PlatoClient.update_appointment` clears the appointment caches and marks
  both days dirty, like a booking. `dry_run: true` does everything but the PUT
  and sends nothing.
- **Response:** `200 {ok, dry_run, reference, clinician_name, service,
  old_date, old_time, new_date, new_time}`; `reference` is `GOJI-` + the last 6
  of the appointment id (the same reference a website/WhatsApp booking got).
  Errors `{ok:false, error, code}`: `400 invalid|too_far`, `404 not_found`,
  `409 ambiguous|late_change|unsupported|slot_taken`, `502 plato_error`.
- **After a real move (never a dry run):** a short clinic email
  "Rescheduled via WhatsApp assistant" (`send_admin_reschedule_email`, CCs the
  clinician; best effort), and the booking-confirmed callback with the new
  date/time and `source: "whatsapp"` so the chat's booked note updates.
- **Verify once on a test patient in Plato before go-live** that PUT with new
  start/end moves the appointment in the calendar and keeps the patient link
  and notes; that the `YYYY-MM-DD HH:MM:SS` format is accepted on PUT; whether
  `endtime` is required (we always send it); and that writing `description`
  back doesn't mangle it (HTML/escaping).

### `POST /internal/cancel` (WhatsApp assistant)
Cancels one existing appointment. `cancel_appointment` in `booking.py`; same
token rules as `/internal/book`.
- **Body:** `{phone, patient_id?, date: "YYYY-MM-DD", time: "HH:MM", dry_run:
  bool}` (SGT wall clock). Non-boolean `dry_run` or bad values → `400 invalid`.
- **Finding it:** same as `/internal/reschedule` (`_find_appointment`): `404
  not_found`, `409 ambiguous`.
- **Policy:** less than 24 hours ahead → `409 late_change` (staff apply the
  fee policy). Home visits (three appointments) and anything not on a known
  clinician's calendar → `409 unsupported`.
- **Write:** `DELETE /appointment/{id}`. Goji's Plato has no cancelled flag
  (no appointment carries `cancelled`, `void` or `status`; checked 24 Nov
  2026): staff cancel by deleting, so this does too. The day reads live until
  the next snapshot so the freed slot shows at once. `dry_run: true` does
  everything but the DELETE and sends nothing.
- **Response:** `200 {ok, dry_run, reference, clinician_name, service, date,
  time}`. Errors `{ok:false, error, code}` with the reschedule status codes.
- **After a real cancel:** a clinic email "Cancelled via WhatsApp assistant"
  (`send_admin_cancel_email`, CCs the clinician). Plato keeps nothing once the
  appointment is deleted, so this email is the record.
- **Verify once on the test patient before relying on it** that DELETE frees
  the slot in Plato's calendar.

## Shop checkout (`/api/shop/*`): going live (status 2026-11-30)

The website shop (`/shop`) posts the cart to `POST /api/shop/checkout`, which
prices it in Stripe and returns a Checkout URL (`shop.py`). On 2026-11-30 the
buyer sees "Checkout didn't open" everywhere. Two separate causes, both found
in the Cloud Run logs; the site's cart request is fine.

**1. Production (`goji-booking`, called from www.gojiphysio.com).** The service
has **no Stripe key**: the logs show `ERROR shop checkout failed: STRIPE_API_KEY
not set` and a 502. Neither `deploy.sh` nor `.github/workflows/deploy-booking.yml`
mounts one, and Secret Manager only holds `stripe-test-key`. The live shop has
never taken a payment.

Go-live status (2026-11-30):
- [x] PayNow and cards are on in Stripe's default payment method configuration.
- [x] Live catalogue synced (`../shop/stripe_catalog.py --apply`, live key):
  17 products/prices/links; `shop_links.live.json` updated. The old Private
  Pilates links at the intro prices were deactivated.
- [x] `gift-box-postpartum` in live Stripe: price confirmed at $199 and
  `inferred` dropped from `catalog.json` (2026-12-01); **re-run the live sync**
  (`../shop/stripe_catalog.py --apply`, live key) to create it; done 2026-12-01. Before that the
  gift box fails at checkout with "unknown item". The cart picks it up within
  5 minutes (`PRICE_CACHE_S`); no redeploy needed.
- [x] Live webhook `we_1UhMQH...` to `https://booking.gojiphysio.com/api/stripe/webhook`
  for `checkout.session.completed` and `checkout.session.async_payment_succeeded`.
- [x] Secret Manager: `stripe-live-key` (restricted key) and
  `stripe-webhook-secret`, both readable by `dashboard-sa`.
- [x] `deploy.sh` and the workflow mount both secrets and set
  `SHOP_PLATO_DOCTOR=SHP` (the workflow used to drop it) and
  `SHOP_PLATO_DRY_RUN` (repo variable, default `1`).
- [ ] Test order 1, dry run: one pair of socks, collection, PayNow. Check the
  thanks page, the team email, the webhook's 200 in Stripe and `shop DRY RUN`
  in the logs; then refund.
- [ ] Turn on Plato writes: repo variable `SHOP_PLATO_DRY_RUN=0`, re-run the
  workflow. Test order 2 with delivery: a finalised Plato invoice under doctor
  SHP, payment mode Stripe, ref = PaymentIntent, and `plato_invoice_id` on the
  PaymentIntent. Refund in Stripe **and** void the invoice in Plato: a refund
  never touches Plato.
- [ ] Optional: `SHOP_STRIPE_TOS=1` makes buyers tick the shop policy.

A live-mode order bills the real buyer's Plato record (only test-mode orders go
to `ZZ Goji Shop Test`).

**2. Branch previews (`goji-shop-sandbox`, Stripe test mode).** The sandbox only
accepts the Origins in its `CORS_ORIGIN`, which was set to the old shop branch
alias (`claude-website-shop-feasibil.goji-bgb.pages.dev`). A preview on any
other branch gets a 204 preflight and then the browser blocks the POST, so
checkout never opens. `deploy_sandbox.sh` now lists the
`feat-shop-copy-ux-refresh` alias too; **re-run `bash deploy_sandbox.sh`** to
apply it (not yet deployed). Every new branch alias must be added the same way,
or set `CORS_ORIGIN=... bash deploy_sandbox.sh` for a one-off.

Tried so far: confirmed the site posts `{items, ref, fulfilment?, gift_message?}`
unchanged; read the logs for both services (`gcloud logging read` on
`/api/shop`); compared the services' env and Secret Manager. No deploys or
Stripe changes made.

## Config to keep in sync
`config.py` mirrors the website's `src/lib/services.ts` + `clinicians.ts`
(calendar `color`s, doctor codes, service→calendar/type). Source of truth is
Plato's `onlineapptbooking/list`.

## Run / test / deploy
- Tests: `cd scripts && python -m pytest booking/ -q` (what CI runs)
- Probe live availability (read-only): `PLATO_API_KEY=… python3 -m booking.probe_availability 2026-07-18 physiotherapy`
- Deploy: `bash deploy.sh` (see the header — needs `plato-api-key`,
  `turnstile-secret`, optional `gmail-app-password`; `WA_AGENT_URL=… bash
  deploy.sh` turns on the WhatsApp assistant's route and callback and then also
  needs `wa-agent-internal-token`, same in CI via the `WA_AGENT_URL` repo
  variable; add `booking_funnel_events` to `deploy_admin.sh` grants first).
