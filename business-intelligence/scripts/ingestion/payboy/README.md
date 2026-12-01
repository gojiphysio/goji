# Payboy leave ingestion

Read-only web login and XLSX export using Payboy's existing Rails interface. No
paid connector or permanently logged-in computer is needed. A fresh session is
created on each execution; cookies and the source workbook stay in memory.
The interface is not a documented public API: schema/login changes fail closed
and leave the last successful warehouse snapshot intact.

## Production

- Project `goji-bi`, region `asia-southeast1`, Cloud Run Job `payboy-ingest`.
- Dedicated runtime account `payboy-sa@goji-bi.iam.gserviceaccount.com`.
- Secret Manager `payboy-login` contains JSON with `email` and `password`.
  Mounted as `PAYBOY_LOGIN_JSON`; never put its value in command arguments/git.
- `BQ_PROJECT=goji-bi`, `PAYBOY_HISTORY_START=2026-01-01`,
  `PAYBOY_EXPORT_BUCKET=goji-bi-payboy-exports`.
- Scheduler `payboy-weekly`: Monday 06:23 Asia/Singapore (`23 6 * * 1`).
- Scheduler `payboy-monthly`: first day 06:37 Asia/Singapore (`37 6 1 * *`).
- Both call the Cloud Run Jobs v1 `:run` API using OAuth as `scheduler-sa`.
  Each has one task, no automatic retry, and a ten-minute timeout.
- Each run refreshes all history since January 2026 through the end of next
  month, catching revised approvals and historical corrections. It writes a
  sanitised CSV to the private export bucket under `YYYY-MM/`, then atomically
  appends leave, work patterns and a manifest to BigQuery. Archives expire after
  365 days; BigQuery retains versioned snapshots.

Payboy report template **Goji BI - leave availability** (created as ID 79925)
has columns `[1,11,15,16,19,20]`. Keep this template unchanged; the job discovers
it by name and checks its columns. Existing full reports are unchanged. Only
approved applications for these explicitly mapped clinicians are requested:

| Payboy employee | Clinician |
|---|---|
| 380885 | PCL — Cheryl |
| 380888 | PCN — Claire |
| 380887 | PKN — Kristy |
| 395497 | ICT — Camille |

Names are used transiently to match the report; stored data uses clinician IDs.
Leave reasons/types, medical information, NRIC, contact details, bank details,
salary and the full employee profile are not retained. Profile requests are
required to extract allowlisted payroll work patterns, then discarded.

## Analysis contract

- `marts.fct_payboy_leave`: approved date spans, AM/PM, charged days and reported
  days within the export range. Start/end dates are inclusive.
- `marts.fct_payboy_work_patterns`: effective payroll patterns, employment dates
  and schedule flags. **Clinical capacity remains explicitly unverified.**
- `marts.fct_payboy_sync_status`: last success, coverage, counts and `is_stale`
  after eight days (or before the first load). Check this before analysis.
- `stg.payboy_snapshots` selects the latest manifest's entire run, including a
  zero-leave export. Cancelled/deleted applications therefore disappear.

Do not use charged days as absence hours. Payboy can charge zero for a half-day
absence on a payroll non-working day; a two-date span can charge only one day.
Do not multiply calendar days by eight. Payroll weekdays/hours are not verified
clinical rosters (Camille is explicitly schedule-based). To calculate actual
utilisation, reconcile appointment rosters, holidays, breaks and non-clinical
time, subtract only leave overlapping scheduled clinical time, then divide
completed treatment minutes by the remaining clinical minutes. Leave imports
alone do not establish that denominator.

## Deployment and operation

Tests and deployment live in `deploy-dashboard.yml`, gated by repository variable
`PAYBOY_ENABLED=true`. Source changes deploy from main; do not manually deploy
unreviewed source. One-time provisioning: run `schema.sql`, create the private
bucket and runtime account, grant runtime `bigquery.jobUser` at project scope,
`bigquery.dataEditor` only on `raw_payboy`, `secretAccessor` only on `payboy-login`,
and `storage.objectCreator` only on the archive bucket. Dashboard's existing
project dataViewer grant covers the new views. Scheduler needs `run.invoker` on
this job. The deployer needs its existing serviceAccountUser/build permissions.

```sh
python -m pytest test_extract.py -q
gcloud run jobs execute payboy-ingest --project=goji-bi --region=asia-southeast1 --wait
gcloud run jobs logs read payboy-ingest --project=goji-bi --region=asia-southeast1 --limit=30
bq query --use_legacy_sql=false 'SELECT * FROM `goji-bi.marts.fct_payboy_sync_status`'
```

Use `PAYBOY_DRY_RUN=true` for source validation without archive/warehouse writes.
The logs contain aggregate counts, coverage, run ID and fixed error descriptions;
they never log credentials, full request URLs, response bodies or employee names.
The report period, clinician set, required columns and approval state are checked;
ambiguous concurrent export downloads fail closed. Avoid manually generating a
leave report while this job runs. Failed jobs are visible in Cloud Run; the
freshness view marks data stale. No email/Slack notification has been configured.

After a Payboy password change, add a new JSON version to `payboy-login` through
Secret Manager (the next run uses `latest`); never commit it. To pause, pause both
Scheduler jobs. To add a clinician, verify their Payboy ID and Plato clinician ID,
extend `EMPLOYEES`, test, and deploy through a PR.
