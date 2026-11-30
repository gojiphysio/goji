"""
goji-booking — the public booking backend for the website /book flow.

Runs on Cloud Run as its own service (like goji-links), single instance /
single gunicorn worker so the per-clinician locks in booking.py are
authoritative. Holds the Plato key server-side; the static site calls it via
CORS. Endpoints:
  GET  /api/availability?service=&date=&clinician=&home=  -> free 30-min slots
  GET  /api/availability-summary?service=&month=&...      -> dates with any slot
  POST /api/book                                          -> create the booking
  POST /api/track                                         -> funnel event (fire-and-forget)
  POST /internal/refresh-snapshot                         -> re-page Plato (Cloud Scheduler, 5 min)
  POST /api/shop/checkout  {items:[{key,qty,amount?}], fulfilment?, gift_message?} -> {url} of a Stripe Checkout
  POST /api/shop/confirm   {session_id}                   -> paid Stripe checkout -> Plato invoice
  POST /api/stripe/webhook                                -> same, from Stripe (signed)
  POST /internal/book                                     -> WhatsApp assistant booking (X-Internal-Token)
  POST /internal/reschedule                               -> WhatsApp assistant moves an appointment (same token)
  POST /plato/webhook/<token>                             -> Plato patient:upsert/merge -> marts.dim_patient_contact
  POST /internal/cancel                                   -> WhatsApp assistant cancels an appointment (same token)
  GET  /healthcheck
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone

import requests
from flask import Flask, jsonify, redirect, request

from .availability import SGT, derive_availability, derive_available_days
from .booking import (BookingError, cancel_appointment, confirm_appointment,
                      create_booking, reschedule_appointment)
from .config import CLINICIANS, MAX_ADVANCE_DAYS, SAME_DAY_LEAD_MINUTES, SERVICES
from .plato import PlatoBusy, PlatoClient, PlatoError, PlatoThrottled, one_record
from . import confirmations, formlink, mailer, patient_contacts
from . import shop

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("goji-booking")

app = Flask(__name__)

CORS_ORIGIN = os.environ.get("CORS_ORIGIN", "https://www.gojiphysio.com")
# Comma-separated; the request's Origin is echoed back when it is one of these
# (the shop-test service also serves the Cloudflare branch preview).
CORS_ORIGINS = [o.strip().rstrip("/") for o in CORS_ORIGIN.split(",") if o.strip()]
PROJECT = os.environ.get("GCP_PROJECT", "goji-bi")
FUNNEL_TABLE = f"{PROJECT}.marts.booking_funnel_events"
WEB_EVENT_TABLE = f"{PROJECT}.marts.web_session_events"
CONTACT_TABLE = f"{PROJECT}.marts.dim_patient_contact"
# Progress stages plus "stuck" events that make silent drop-off visible:
#   availability_empty — picked a date with no free slots (server-side)
#   validation_error   — bad phone/email on the form (client-side)
#   book_error         — submit failed (server-side; `detail` = the reason code)
# and step-2 behaviour events so the clinician/date/time drop-off is legible:
#   date_picked        — clicked a calendar date (`detail` = the date)
#   availability_error — the times fetch failed in the browser (`detail` = date)
#   clinician_changed  — switched the preferred-clinician option (`detail` = id)
VALID_STAGES = {"page_view", "service_selected", "time_selected", "details",
                "submitted", "confirmed",
                "availability_empty", "availability_error", "validation_error",
                "book_error", "date_picked", "clinician_changed"}
# The subset the browser may send to the public /api/track. The rest are logged
# server-side only: `confirmed`, `book_error` and `availability_empty` are facts
# the server observed, so accepting them from anyone would let a script forge
# bookings in the funnel and plant arbitrary `detail` text (an HTML payload in a
# forged book_error code reached the dashboard's "Stuck" line, 2026-11-12).
# Keep in sync with the website's FunnelStage type in src/lib/booking.ts.
CLIENT_STAGES = VALID_STAGES - {"confirmed", "book_error", "availability_empty"}
# Attribution fields the browser may attach (first-touch, from the landing
# beacon) so a booking event can be traced to how the visitor arrived.
ATTRIB_KEYS = ("visitor_id", "utm_source", "utm_campaign", "gclid", "go_click_id")

_plato: PlatoClient | None = None
_bq = None
_init_lock = threading.Lock()

# Short-lived availability cache: repeated lookups for the same
# (service, date, clinician, home) — a user clicking around dates/times, or
# several visitors on the same day — reuse one derivation instead of hitting
# Plato each time. Safe because create_booking re-derives under a lock before
# writing, so a slot that fills within the TTL is still caught at submit.
AVAIL_TTL_S = float(os.environ.get("AVAIL_CACHE_TTL", "45"))
_avail_cache: dict[tuple, tuple[float, dict]] = {}
_avail_cache_lock = threading.Lock()
# If Plato fails on a cache miss, an older answer beats an error screen: a day's
# slots up to this old are served (the submit re-checks fresh, so the worst case
# is "that time is no longer available"). Month shading has no such cap — it
# only paints the calendar.
AVAIL_STALE_MAX_S = float(os.environ.get("AVAIL_STALE_MAX", "1800"))

# Month-summary cache (which dates have ANY slot — the calendar shading on the
# website). Cached longer than per-day availability: it only paints the
# calendar, and the visitor's actual date pick (and the submit, under a lock)
# still checks day-level truth fresh.
SUMMARY_TTL_S = float(os.environ.get("AVAIL_SUMMARY_CACHE_TTL", "300"))
_summary_cache: dict[tuple, tuple[float, dict]] = {}

# The availability snapshot (see SNAPSHOT_MAX_AGE_S in plato.py). The refresh
# endpoint is unauthenticated on purpose — no secret to mint or rotate — so it
# throttles itself instead: however often it is hit, Plato is paged at most
# once per SNAPSHOT_MIN_INTERVAL_S, the same as the scheduler alone.
SNAPSHOT_MIN_INTERVAL_S = float(os.environ.get("SNAPSHOT_MIN_INTERVAL", "240"))
# The deep healthcheck fails once the snapshot is this old (the scheduler or
# the refresh is broken; the form has fallen back to live Plato reads)...
SNAPSHOT_ALERT_AGE_S = float(os.environ.get("SNAPSHOT_ALERT_AGE", "1200"))
# ...but not in the first minutes after a cold start, before the first tick.
SNAPSHOT_GRACE_S = float(os.environ.get("SNAPSHOT_GRACE", "600"))
_snapshot_lock = threading.Lock()
_snapshot_last_try = float("-inf")
_STARTED = time.monotonic()


def plato() -> PlatoClient:
    global _plato
    if _plato is None:
        with _init_lock:
            if _plato is None:
                _plato = PlatoClient()
    return _plato


def bq():
    global _bq
    if _bq is None:
        with _init_lock:
            if _bq is None:
                from google.cloud import bigquery
                _bq = bigquery.Client(project=PROJECT)
    return _bq


@app.after_request
def _cors(resp):
    origin = (request.headers.get("Origin") or "").rstrip("/")
    resp.headers["Access-Control-Allow-Origin"] = origin if origin in CORS_ORIGINS else CORS_ORIGINS[0]
    resp.headers["Vary"] = "Origin"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


@app.route("/healthcheck")
def healthcheck():
    """Liveness only: is the container up. Deliberately does NOT touch Plato.

    This stayed a cheerful 200 through the whole 2026-09-01 outage while /book
    was unusable, which is why the uptime check watches /healthcheck/deep."""
    return "ok", 200


# Readiness cache: the deep check costs a Plato read, and Plato's budget is 20
# req/min for the entire clinic. One derivation per DEEP_TTL_S is plenty for a
# 5-minute uptime check, and it stops a bot hammering the URL from eating the
# booking form's budget.
DEEP_TTL_S = float(os.environ.get("DEEP_HEALTH_CACHE_TTL", "60"))
# How far ahead the check looks for a bookable date. Wide enough that a
# genuinely full stretch (holiday week) can't trip the alert on its own, but
# still a single Plato appointments fetch.
DEEP_HORIZON_DAYS = int(os.environ.get("DEEP_HEALTH_HORIZON_DAYS", "14"))
DEEP_SERVICE = os.environ.get("DEEP_HEALTH_SERVICE", "physiotherapy")
_deep_cache: tuple[float, dict, int] | None = None
_deep_lock = threading.Lock()


@app.route("/healthcheck/deep")
def healthcheck_deep():
    """Readiness: can a visitor actually get times on /book right now?

    Exercises the real failure surface end to end — Plato auth, the appointments
    fetch, the online-booking config (including the shape guard that the
    2026-09-01 cache-poisoning bug slipped past), and slot derivation — then
    asserts at least one bookable date exists in the next DEEP_HORIZON_DAYS.

    200 `{"ok": true, ...}`   — the booking form works.
    503 `{"ok": false, ...}`  — it does not; `reason` says which failure it is:
        `derivation_failed`   — Plato or our derivation threw (the 502 the
                                visitor sees as "We couldn't load times just now")
        `no_bookable_dates`   — it ran clean but returned an empty calendar
        `snapshot_stale`      — the 5-minute snapshot refresh has stopped, so
                                every click is back on live Plato reads

    Uses one range fetch, which the Plato client caches, and the whole answer is
    cached for DEEP_TTL_S. Public by design: the uptime check is unauthenticated
    and the payload is a date list, no patient data.
    """
    global _deep_cache
    nowm = time.monotonic()
    with _deep_lock:
        if _deep_cache and nowm - _deep_cache[0] < DEEP_TTL_S:
            return jsonify(_deep_cache[1]), _deep_cache[2]

    today = datetime.now(SGT).date()
    start = today + timedelta(days=1)  # lead time: Plato's min_days, no same-day
    end = min(today + timedelta(days=DEEP_HORIZON_DAYS),
              today + timedelta(days=MAX_ADVANCE_DAYS))
    started = time.monotonic()
    try:
        days = derive_available_days(plato(), DEEP_SERVICE, start, end)
    except PlatoBusy as e:
        # Plato's request budget is spent, not broken: the range is part-paged.
        # Paging an outage's worth of alerts out of a busy minute helps nobody;
        # real breakage (auth, shape, derivation) still raises something else.
        log.info("deep healthcheck: Plato busy (%s)", e)
        payload = {"ok": True, "busy": True, "service": DEEP_SERVICE,
                   "window": [start.isoformat(), end.isoformat()], "detail": str(e)}
        status = 200
    except Exception as e:
        log.error("deep healthcheck failed (%s %s..%s): %s",
                  DEEP_SERVICE, start, end, e, exc_info=True)
        payload = {"ok": False, "reason": "derivation_failed", "error": str(e),
                   "service": DEEP_SERVICE,
                   "window": [start.isoformat(), end.isoformat()]}
        status = 503
    else:
        ok = bool(days)
        if not ok:
            log.error("deep healthcheck: no bookable dates for %s in %s..%s",
                      DEEP_SERVICE, start, end)
        payload = {"ok": ok, "service": DEEP_SERVICE,
                   "window": [start.isoformat(), end.isoformat()],
                   "bookable_dates": len(days),
                   "first_available": days[0] if days else None,
                   "took_ms": int((time.monotonic() - started) * 1000)}
        if not ok:
            payload["reason"] = "no_bookable_dates"
        status = 200 if ok else 503

    age = plato().snapshot_age_s()
    payload["snapshot_age_s"] = None if age is None else int(age)
    if (status == 200 and time.monotonic() - _STARTED > SNAPSHOT_GRACE_S
            and (age is None or age > SNAPSHOT_ALERT_AGE_S)):
        log.error("deep healthcheck: availability snapshot is %s",
                  "missing" if age is None else f"{age:.0f}s old")
        payload.update(ok=False, reason="snapshot_stale")
        status = 503

    with _deep_lock:
        _deep_cache = (nowm, payload, status)
    return jsonify(payload), status


@app.route("/internal/refresh-snapshot", methods=["POST"])
def refresh_snapshot():
    """The 5-minute Cloud Scheduler tick: refresh the availability snapshot,
    then run the confirmation-email sweep (confirmations.py), which throttles
    itself and catches staff bookings the Plato webhook missed. Riding this
    tick saves a second scheduler job and its auth; the sweep never changes
    the snapshot's answer."""
    resp = _refresh_snapshot()
    _confirmations_sweep()
    return resp


_FORM_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Goji Physiotherapy</title></head>
<body style="font-family:Arial,Helvetica,sans-serif;max-width:480px;margin:48px auto;padding:0 20px;color:#222;line-height:1.5">
<h1 style="font-size:20px;color:#1f5f4a">Goji Physiotherapy</h1><p>{message}</p>
<p>Questions? <a href="https://go.gojiphysio.com/confirm-wa">WhatsApp us on +65 8377 0401</a>.</p></body></html>"""


@app.route("/form/<token>")
def registration_form(token: str):
    """The registration-form link in every booking message (formlink.py):
    forwards to the right Plato form for this appointment, worked out now, so
    the link never goes stale. Already registered: a "you're all set" page."""
    aid = formlink.verify(token, INTERNAL_TOKEN)
    if not aid:
        return _FORM_PAGE.format(message="This link isn't valid. Please WhatsApp us and "
                                         "we'll send you the registration form."), 404
    try:
        state, url = confirmations.form_destination(plato(), aid)
    except Exception as e:
        log.warning("registration form link failed: %s", e)
        return _FORM_PAGE.format(message="We couldn't open your registration form just now. "
                                         "Please try again in a minute."), 503
    log.info("registration form link opened (%s)", state)
    if state == "form":
        return redirect(url, 302)
    if state == "done":
        return _FORM_PAGE.format(message="You're all set: we already have your registration "
                                         "form. See you soon!")
    return _FORM_PAGE.format(message="We couldn't find this appointment. If you still need "
                                     "the registration form, please WhatsApp us."), 404


def _confirmations_sweep() -> None:
    if not confirmations.enabled():
        return
    try:
        stats = confirmations.sweep(plato(), bq())
        if stats.get("candidates"):
            log.info("confirmations sweep: %s", stats)
    except Exception as e:
        log.warning("confirmations sweep failed: %s", e)


def _refresh_snapshot():
    """Re-page the bookable window into the availability snapshot.

    Called by Cloud Scheduler (`booking-snapshot-refresh`, every 5 min, off the
    ingest jobs' minutes). Also keeps the single instance warm, so the snapshot
    is almost never cold. 200 with stats when refreshed or skipped; 503 when
    Plato couldn't serve the window in time (the previous snapshot keeps serving
    until it ages out)."""
    global _snapshot_last_try
    if not _snapshot_lock.acquire(blocking=False):
        return jsonify({"ok": True, "skipped": "refresh in progress"})
    try:
        nowm = time.monotonic()
        if nowm - _snapshot_last_try < SNAPSHOT_MIN_INTERVAL_S:
            return jsonify({"ok": True, "skipped": "refreshed recently",
                            "age_s": plato().snapshot_age_s()})
        _snapshot_last_try = nowm
        today = datetime.now(SGT).date()
        start, end = today, today + timedelta(days=MAX_ADVANCE_DAYS)
        try:
            stats = plato().refresh_snapshot(start.isoformat(), end.isoformat())
        except PlatoError as e:  # PlatoBusy / PlatoThrottled / transport
            log.warning("snapshot refresh failed: %s", e)
            return jsonify({"ok": False, "error": str(e),
                            "age_s": plato().snapshot_age_s()}), 503
        # Answers derived from the old snapshot would outlive it otherwise.
        with _avail_cache_lock:
            _avail_cache.clear()
            _summary_cache.clear()
        log.info("snapshot refreshed: %s", stats)
        # Same tick: patients Plato changed that the webhook didn't bring
        # (patient_contacts.catch_up). Never fails the refresh.
        try:
            contacts = patient_contacts.catch_up(plato(), bq(), CONTACT_TABLE)
            if contacts["written"] or contacts["failed"]:
                log.info("patient catch-up: %s", contacts)
        except Exception as e:
            log.warning("patient catch-up skipped: %s", e)
        return jsonify({"ok": True, **stats})
    finally:
        _snapshot_lock.release()


def _same_day_lead():
    """`same_day=1` asks for today's slots too, which only the WhatsApp
    assistant may see (the website keeps Plato's no-same-day rule). Returns
    (lead minutes or None, error response or None): the internal token is
    required, so the public site can't get same-day slots by adding the param."""
    if request.args.get("same_day", "") not in ("1", "true", "yes"):
        return None, None
    token = request.headers.get("X-Internal-Token", "")
    if not (INTERNAL_TOKEN and hmac.compare_digest(token.encode(), INTERNAL_TOKEN.encode())):
        return None, (jsonify({"error": "forbidden"}), 403)
    return SAME_DAY_LEAD_MINUTES, None


@app.route("/api/availability")
def availability():
    service = request.args.get("service", "")
    if service not in SERVICES:
        return jsonify({"error": "unknown service"}), 400
    same_day_lead, refused = _same_day_lead()
    if refused:
        return refused
    try:
        day = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        return jsonify({"error": "bad date"}), 400
    home = request.args.get("home", "") in ("1", "true", "yes")
    clinician = request.args.get("clinician") or None
    focus = request.args.get("focus") or None
    variant = request.args.get("variant") or None

    cache_key = (service, day.isoformat(), clinician or "", focus or "", variant or "", home,
                 same_day_lead)
    nowm = time.monotonic()
    with _avail_cache_lock:
        hit = _avail_cache.get(cache_key)
        if hit and nowm - hit[0] < AVAIL_TTL_S:
            return jsonify(hit[1])

    try:
        avail = derive_availability(plato(), service, day,
                                    clinician_id=clinician, focus=focus, variant=variant, home=home,
                                    same_day_lead=same_day_lead)
    except Exception as e:  # Plato hiccup — serve the last answer if we have one
        with _avail_cache_lock:
            stale = _avail_cache.get(cache_key)
        if stale and nowm - stale[0] < AVAIL_STALE_MAX_S:
            log.warning("availability failed (%s %s): %s — serving a %.0fs-old answer",
                        service, day, e, nowm - stale[0])
            return jsonify(stale[1])
        if isinstance(e, PlatoThrottled):
            # Out of Plato budget for a few seconds (the key is shared with the
            # ingestion jobs). Not an outage: tell the browser when to ask again
            # so it waits it out instead of showing "couldn't load times".
            retry = max(2, min(int(e.retry_after_s) + 1, 20))
            log.info("availability throttled (%s %s): %s", service, day, e)
            return jsonify({"error": "loading", "times": [], "retry_after": retry}), 503
        log.warning("availability failed (%s %s): %s", service, day, e, exc_info=True)
        return jsonify({"error": "unavailable", "times": []}), 502
    times = sorted({t for slots in avail.values() for t in slots})
    # A date with zero free slots is a silent drop-off point: the visitor picked
    # a day and hit a dead end. Log it (server-side, so it's authoritative) with
    # the service+date as detail. session_id comes from the query so it ties into
    # that visitor's funnel; skipped if the browser didn't send one.
    if not times:
        _track_async("availability_empty", request.args.get("session_id"),
                     service, request.headers.get("User-Agent"),
                     request.headers.get("Referer"),
                     detail=f"{service}:{day.isoformat()}")
    payload = {
        "date": day.isoformat(),
        "times": times,
        "by_clinician": avail,
        "clinicians": [{"id": cid, "name": CLINICIANS[cid]["name"]} for cid in avail],
    }
    with _avail_cache_lock:
        _avail_cache[cache_key] = (nowm, payload)
    return jsonify(payload)


@app.route("/api/availability-summary")
def availability_summary():
    """Which dates in a calendar month have at least one bookable slot.

    Feeds the website's calendar shading and its first-free-date auto-pick, so
    a visitor never clicks through empty dates hunting for availability. One
    derivation covers the month (a single Plato appointments fetch)."""
    service = request.args.get("service", "")
    if service not in SERVICES:
        return jsonify({"error": "unknown service"}), 400
    same_day_lead, refused = _same_day_lead()
    if refused:
        return refused
    month_s = request.args.get("month", "")
    try:
        month_start = datetime.strptime(month_s, "%Y-%m").date()
    except ValueError:
        return jsonify({"error": "bad month"}), 400
    home = request.args.get("home", "") in ("1", "true", "yes")
    clinician = request.args.get("clinician") or None
    focus = request.args.get("focus") or None
    variant = request.args.get("variant") or None

    # Clamp to [today, today + MAX_ADVANCE_DAYS] (SGT — the clinic's clock, not
    # the server's UTC). Rule-level min/max_days still apply per day inside the
    # derivation; this just bounds the work to the bookable window.
    today = datetime.now(SGT).date()
    next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    start = max(month_start, today)
    end = min(next_month - timedelta(days=1), today + timedelta(days=MAX_ADVANCE_DAYS))
    if start > end:
        return jsonify({"month": month_s, "available": []})

    cache_key = (service, month_s, clinician or "", focus or "", variant or "", home,
                 same_day_lead)
    nowm = time.monotonic()
    with _avail_cache_lock:
        hit = _summary_cache.get(cache_key)
        if hit and nowm - hit[0] < SUMMARY_TTL_S:
            return jsonify(hit[1])

    try:
        days = derive_available_days(plato(), service, start, end,
                                     clinician_id=clinician, focus=focus, variant=variant, home=home,
                                     same_day_lead=same_day_lead)
    except PlatoBusy as e:
        # Not a failure: the month is only part-paged because Plato's request
        # budget is 20/min and a month is ~25 pages. Progress is kept, so the
        # browser retrying in a few seconds resumes it. Serve the last shading
        # we had if there is one.
        with _avail_cache_lock:
            stale = _summary_cache.get(cache_key)
        if stale:
            return jsonify(stale[1])
        log.info("availability summary still loading (%s %s): %s", service, month_s, e)
        return jsonify({"error": "loading", "available": []}), 503
    except Exception as e:  # Plato hiccup — the calendar degrades to unshaded
        with _avail_cache_lock:
            stale = _summary_cache.get(cache_key)
        if stale:
            log.warning("availability summary failed (%s %s): %s — serving a %.0fs-old answer",
                        service, month_s, e, nowm - stale[0])
            return jsonify(stale[1])
        log.warning("availability summary failed (%s %s): %s", service, month_s, e,
                    exc_info=True)
        return jsonify({"error": "unavailable", "available": []}), 502
    payload = {"month": month_s, "available": days}
    with _avail_cache_lock:
        _summary_cache[cache_key] = (nowm, payload)
    return jsonify(payload)


# Abuse limit for the public booking endpoint (2026-11-12: a scanner created
# real Plato appointments). In-memory is enough: the service runs with
# --max-instances=1. A cold start resets the counts, which only errs lenient.
# Per contact only, not per IP: Singapore mobile carriers put many customers
# behind one IP, and Turnstile (below) is what stops scripts (2026-11-13).
# 10, not 2: patients book a whole course at once (2026-11-29). The cap still
# bounds slot hoarding, mail to a typed-in address, and the window when
# Turnstile fails open. WhatsApp bookings count toward it but are not capped.
BOOKINGS_PER_CONTACT_DAY = int(os.environ.get("BOOKINGS_PER_CONTACT_DAY", "10"))
_hits: dict[str, list[float]] = {}
_hits_lock = threading.Lock()
RATE_LIMITED_MSG = ("Your earlier bookings are confirmed. To book more "
                    "sessions, message us on WhatsApp and we'll help you.")


def _client_ip() -> str:
    """Cloud Run appends the real client address as the LAST X-Forwarded-For
    entry; anything before it is whatever the caller sent, so never trust it."""
    xff = request.headers.get("X-Forwarded-For", "")
    return (xff.split(",")[-1].strip() if xff else "") or (request.remote_addr or "?")


def _count(key: str, window_s: float) -> int:
    """How many hits `key` has inside the window (prunes older ones)."""
    now = time.monotonic()
    with _hits_lock:
        ts = [t for t in _hits.get(key, []) if now - t < window_s]
        if ts:
            _hits[key] = ts
        else:
            _hits.pop(key, None)
        return len(ts)


def _hit(*keys: str) -> None:
    now = time.monotonic()
    with _hits_lock:
        for k in keys:
            _hits.setdefault(k, []).append(now)


def _contact_keys(draft: dict) -> list[str]:
    phone = "".join(ch for ch in str(draft.get("phone") or "") if ch.isdigit())
    email = str(draft.get("email") or "").strip().lower()
    return [k for k in (phone and f"phone:{phone[-8:]}", email and f"email:{email}") if k]


def _over_limit(draft: dict) -> bool:
    return any(_count(f"ok:{k}", 86400) >= BOOKINGS_PER_CONTACT_DAY
               for k in _contact_keys(draft))


# Bot check for /api/book. The limit above caps how much a bot can do; this
# keeps it from booking at all. Three layers, cheapest first:
#   - honeypot: the form has a hidden field (`company_url`) people never see;
#     anything that fills it is a script.
#   - fill time: the form reports ms since it loaded. A 3-step form finished in
#     under BOOK_MIN_FILL_MS was not filled by a person. Client-reported, so it
#     only stops naive bots; a caller that omits it is let through (an open tab
#     may still run the older form).
#   - Turnstile: when TURNSTILE_SECRET is set, the form's Cloudflare Turnstile
#     token is required and verified with Cloudflare. This is the real gate, and
#     the only layer a direct API caller cannot fake.
BOOK_MIN_FILL_MS = int(os.environ.get("BOOK_MIN_FILL_MS", "3000"))
TURNSTILE_SECRET = os.environ.get("TURNSTILE_SECRET", "").strip()
TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
BOT_CHECK_MSG = ("We couldn't verify this booking. Please try again, or message "
                 "us on WhatsApp and we'll book you in.")


def _turnstile_ok(token: str, ip: str) -> bool:
    """Ask Cloudflare whether the form's Turnstile token is genuine. If
    Cloudflare itself can't be reached we let the booking through: an outage
    there must not close the clinic's booking form, and the limits still apply."""
    try:
        r = requests.post(TURNSTILE_VERIFY_URL, timeout=5,
                          data={"secret": TURNSTILE_SECRET, "response": token,
                                "remoteip": ip})
        body = r.json()
    except Exception as e:
        log.warning("turnstile verify unreachable, allowing booking: %s", e)
        return True
    if not body.get("success"):
        log.warning("turnstile rejected token: %s", body.get("error-codes"))
    return bool(body.get("success"))


def _bot_reason(draft: dict, ip: str) -> str | None:
    """Why this submission looks automated, or None if it passes."""
    if str(draft.get("company_url") or "").strip():
        return "honeypot"
    elapsed = draft.get("elapsed_ms")
    if (isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool)
            and elapsed < BOOK_MIN_FILL_MS):
        return "too_fast"
    if TURNSTILE_SECRET:
        token = str(draft.get("turnstile_token") or "").strip()
        if not token:
            return "captcha_missing"
        if not _turnstile_ok(token[:2048], ip):
            return "captcha_failed"
    return None


@app.route("/api/book", methods=["POST", "OPTIONS"])
def book():
    if request.method == "OPTIONS":
        return "", 204
    draft = request.get_json(silent=True) or {}
    ua, ref = request.headers.get("User-Agent"), request.headers.get("Referer")
    attribution = draft.get("attribution") or {}
    ip = _client_ip()
    if _over_limit(draft):
        log.warning("booking rate-limited (ip=%s)", ip)
        _track_async("book_error", draft.get("session_id"), draft.get("service"),
                     ua, ref, detail="rate_limited", attribution=attribution)
        return jsonify({"ok": False, "error": RATE_LIMITED_MSG,
                        "code": "rate_limited"}), 429
    bot = _bot_reason(draft, ip)
    if bot:
        log.warning("booking refused by bot check (%s, ip=%s)", bot, ip)
        _track_async("book_error", draft.get("session_id"), draft.get("service"),
                     ua, ref, detail=f"bot_{bot}", attribution=attribution)
        return jsonify({"ok": False, "error": BOT_CHECK_MSG, "code": "bot_check"}), 400
    try:
        result = create_booking(plato(), draft)
    except BookingError as e:
        status = 409 if e.code == "slot_taken" else 400
        # A failed submit is where a ready-to-book visitor gets stuck. Record it
        # with the reason code so "book_error" drop-off is visible and typed.
        _track_async("book_error", draft.get("session_id"), draft.get("service"),
                     ua, ref, detail=(e.code or "error"), attribution=attribution)
        return jsonify({"ok": False, "error": str(e), "code": e.code}), status
    except Exception:
        log.exception("booking failed")
        _track_async("book_error", draft.get("session_id"), draft.get("service"),
                     ua, ref, detail="plato_error", attribution=attribution)
        return jsonify({"ok": False,
                        "error": "Something went wrong. Please try again or message us."}), 502
    _hit(*(f"ok:{k}" for k in _contact_keys(draft)))
    mailer.send_admin_booking_email(result, draft)     # best-effort
    _confirm_customer(result, draft, "web")            # best-effort
    _track_async("confirmed", draft.get("session_id"), draft.get("service"),
                 ua, ref, attribution=attribution)
    _notify_wa_agent(result, draft, "web")             # best-effort, async
    return jsonify({"ok": True, "reference": result["reference"]})


def _shop_fulfil(session_id: str):
    try:
        return shop.fulfil(session_id, None if shop.sandbox() else plato()), 200
    except shop.ShopError as e:
        status = {"bad_request": 400, "not_found": 404, "unsupported": 400}.get(e.code, 502)
        if status == 502:
            log.error("shop fulfil %s failed: %s", session_id, e)
        return {"ok": False, "status": "error", "code": e.code}, status
    except Exception:
        log.exception("shop fulfil %s failed", session_id)
        return {"ok": False, "status": "error", "code": "plato"}, 502


@app.route("/api/shop/checkout", methods=["POST", "OPTIONS"])
def shop_checkout():
    """Cart -> Stripe Checkout URL. Prices come from Stripe; the browser only
    sends keys, quantities and a voucher amount. Returns to the calling site."""
    if request.method == "OPTIONS":
        return "", 204
    origin = (request.headers.get("Origin") or "").rstrip("/")
    if origin not in CORS_ORIGINS:
        return jsonify({"ok": False, "code": "origin"}), 403
    data = request.get_json(silent=True) or {}
    try:
        url = shop.create_checkout(list(data.get("items") or []), origin, data.get("ref"),
                                   fulfilment=data.get("fulfilment"),
                                   gift_message=data.get("gift_message"))
    except shop.ShopError as e:
        status = 400 if e.code == "bad_request" else 502
        if status == 502:
            log.error("shop checkout failed: %s", e)
        return jsonify({"ok": False, "code": e.code, "error": str(e) if status == 400 else None}), status
    except Exception:
        log.exception("shop checkout failed")
        return jsonify({"ok": False, "code": "stripe"}), 502
    return jsonify({"ok": True, "url": url})


@app.route("/api/shop/confirm", methods=["POST", "OPTIONS"])
def shop_confirm():
    """Called by /shop/thanks with the Checkout Session id from Stripe's
    redirect. The session is re-read from Stripe, so the browser can't fake a
    paid order; an unpaid or already-invoiced session is a no-op."""
    if request.method == "OPTIONS":
        return "", 204
    data = request.get_json(silent=True) or {}
    body, status = _shop_fulfil(str(data.get("session_id") or ""))
    return jsonify(body), status


@app.route("/api/stripe/webhook", methods=["POST"])
def stripe_webhook():
    """Backstop for buyers who close the tab before /shop/thanks loads. A non-2xx
    makes Stripe retry, which is what we want when Plato is briefly down."""
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET")
    payload = request.get_data()
    if not secret or not shop.verify_webhook(payload, request.headers.get("Stripe-Signature", ""), secret):
        return "", 400
    event = request.get_json(silent=True) or {}
    if event.get("type") not in ("checkout.session.completed",
                                 "checkout.session.async_payment_succeeded"):
        return "", 200
    session_id = ((event.get("data") or {}).get("object") or {}).get("id", "")
    body, status = _shop_fulfil(session_id)
    return ("", 200) if status < 500 else (jsonify(body), status)


# The WhatsApp assistant (goji-wa-agent, its own Cloud Run service) books through
# /internal/book, and hears about every real booking on its
# /internal/booking-confirmed. Both directions authenticate with the same shared
# secret (`wa-agent-internal-token` in Secret Manager). Unset = the route does
# not exist and no callback is sent.
INTERNAL_TOKEN = os.environ.get("INTERNAL_TOKEN", "").strip()
WA_AGENT_URL = os.environ.get("WA_AGENT_URL", "").strip()
WA_CALLBACK_TIMEOUT_S = float(os.environ.get("WA_CALLBACK_TIMEOUT", "5"))
INTERNAL_BOOK_UA = "goji-wa-agent"


def _confirm_customer(result: dict, draft: dict, source: str) -> None:
    """The patient's confirmation email. confirmations.py builds the one email
    every booking gets; until CONFIRMATIONS_MODE=live the old mailer email
    still goes to the patient (test mode sends the new one to a test inbox).
    Best effort, like every booking email."""
    if confirmations.legacy_customer_email() and (draft.get("email") or "").strip():
        mailer.send_customer_booking_email(result, draft)
    if confirmations.enabled():
        confirmations.on_booking(plato(), bq(), result, draft, source=source)


def _run_async(fn) -> None:
    """Run `fn` on a daemon thread (a seam the tests replace to run inline)."""
    threading.Thread(target=fn, daemon=True).start()


def _notify_wa_agent(result: dict, draft: dict, source: str) -> None:
    """Tell the assistant a booking was made, so it can acknowledge it in the
    customer's chat (it matches on phone). Best effort: runs on a background
    thread, and any failure is logged and dropped. Never called for dry runs."""
    if not (WA_AGENT_URL and INTERNAL_TOKEN) or result.get("dry_run"):
        return
    url = WA_AGENT_URL.rstrip("/") + "/internal/booking-confirmed"
    body = {
        "phone": str(draft.get("phone") or "").strip(),
        "reference": result.get("reference"),
        "service": result.get("service"),
        "date": result.get("date"),
        "time": result.get("time"),
        "clinician_name": result.get("clinician_name"),
        "source": source,
        # A home visit's WhatsApp confirmation has no clinic address or directions.
        "home": bool(result.get("home")),
        # First name only: the assistant greets with it in the confirmation.
        "first_name": (str(draft.get("name") or "").strip().split() or [""])[0],
        # The go-ahead for the WhatsApp confirmation template: only once the
        # confirmation email is live, so both channels start together.
        "send_template": confirmations.mode() == "live",
        # The registration-form button (formlink.py), when the form is owed.
        "form_token": result.get("form_token", ""),
    }

    def _post():
        try:
            r = requests.post(url, json=body, timeout=WA_CALLBACK_TIMEOUT_S,
                              headers={"X-Internal-Token": INTERNAL_TOKEN})
            if r.status_code >= 300:
                log.warning("wa-agent booking callback returned %s (ref %s)",
                            r.status_code, body["reference"])
        except Exception as e:
            log.warning("wa-agent booking callback failed (ref %s): %s",
                        body["reference"], e)

    _run_async(_post)


def _wa_session_id(draft: dict) -> str:
    """Funnel session for a WhatsApp booking. The assistant may pass its own;
    otherwise one per contact per day, hashed so no phone lands in the table.
    The `wa-` prefix keeps these apart from website sessions."""
    sid = str(draft.get("session_id") or "").strip()
    if sid:
        return sid[:64]
    digits = "".join(ch for ch in str(draft.get("phone") or "") if ch.isdigit())
    day = datetime.now(SGT).date().isoformat()
    return "wa-" + hashlib.sha256(f"{digits[-8:]}:{day}".encode()).hexdigest()[:16]


# Admin tags the WhatsApp assistant may add to a patient in Plato. An allowlist:
# the route can't be used to write anything else to a patient record.
ALLOWED_PATIENT_TAGS = frozenset({"Late change waiver used"})


def _plato_tags(tag_field) -> list[str]:
    """Plato's `tag` field ([{"tag": "..."}], defensively ["..."]) as names."""
    if not isinstance(tag_field, list):
        return []
    out = []
    for t in tag_field:
        name = t.get("tag") if isinstance(t, dict) else t
        if isinstance(name, str) and name.strip():
            out.append(name.strip())
    return out


@app.route("/internal/patient-tag", methods=["POST"])
def internal_patient_tag():
    """Add an allowlisted admin tag to a patient (the WhatsApp assistant, e.g.
    after Chris sends a late-change draft that waives the fee). Reads the
    patient's current tags and writes them back with the new one: Plato
    replaces the tag list as a whole, so sending only the new tag would drop
    the others. `dry_run: true` reads but doesn't write. Same token as
    /internal/book."""
    if not INTERNAL_TOKEN:
        return jsonify({"ok": False, "error": "not found", "code": "not_found"}), 404
    token = request.headers.get("X-Internal-Token", "")
    if not hmac.compare_digest(token.encode(), INTERNAL_TOKEN.encode()):
        return jsonify({"ok": False, "error": "forbidden", "code": "forbidden"}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "Expected a JSON object.", "code": "invalid"}), 400
    patient_id = str(body.get("patient_id") or "").strip()
    tag = str(body.get("tag") or "").strip()
    dry_run = body.get("dry_run", False)
    if not patient_id or not patient_id.replace("-", "").isalnum() or len(patient_id) > 64:
        return jsonify({"ok": False, "error": "Invalid patient_id.", "code": "invalid"}), 400
    if tag not in ALLOWED_PATIENT_TAGS:
        return jsonify({"ok": False, "error": "Tag not allowed.", "code": "invalid"}), 400
    if not isinstance(dry_run, bool):
        return jsonify({"ok": False, "error": "dry_run must be a boolean.", "code": "invalid"}), 400
    try:
        patient = one_record(plato().get(f"/patient/{patient_id}"))
    except Exception as e:
        log.warning("patient-tag: read failed for patient: %s", e)
        return jsonify({"ok": False, "error": "Couldn't read the patient.", "code": "plato_error"}), 502
    if patient is None:
        log.warning("patient-tag: unexpected patient response from Plato")
        return jsonify({"ok": False, "error": "Couldn't read the patient.",
                        "code": "plato_error"}), 502
    current = _plato_tags(patient.get("tag"))
    if tag in current:
        return jsonify({"ok": True, "added": False, "dry_run": dry_run})
    if not dry_run:
        try:
            plato().put(f"/patient/{patient_id}",
                        {"tag": [{"tag": t} for t in current + [tag]]})
            # Read back: on 19 Nov 2026 Plato answered this PUT without error
            # but kept no tags, so a write only counts once it's visible.
            saved = one_record(plato().get(f"/patient/{patient_id}"))
        except Exception as e:
            log.warning("patient-tag: write failed: %s", e)
            return jsonify({"ok": False, "error": "Couldn't update the patient.",
                            "code": "plato_error"}), 502
        if saved is None:
            log.warning("patient-tag: unexpected patient response from Plato on read-back")
            return jsonify({"ok": False, "error": "Couldn't confirm the tag was saved.",
                            "code": "plato_error"}), 502
        if tag not in _plato_tags(saved.get("tag")):
            log.warning("patient-tag: Plato accepted the write but the tag isn't there")
            return jsonify({"ok": False, "error": "Plato didn't save the tag.",
                            "code": "tag_not_saved"}), 502
    return jsonify({"ok": True, "added": True, "dry_run": dry_run})


# Plato's webhook (patient:upsert, patient:merge), registered once with the URL
# https://booking.gojiphysio.com/plato/webhook/<patient_contacts.webhook_token(...)>
# (README "Plato patient webhook"). Plato doesn't sign deliveries, so the path
# token is the guard, and a delivery only names patient ids: every detail is
# read back from Plato with our own key. Plato drops a webhook after 5 failed
# deliveries in 24h and waits 3s for an answer, so this always answers 200
# quickly, and the Plato read runs on a thread we wait on for at most
# PLATO_WEBHOOK_WAIT_S (CPU is only ours during a request).
PLATO_WEBHOOK_WAIT_S = float(os.environ.get("PLATO_WEBHOOK_WAIT", "2"))


@app.route("/plato/webhook/<token>", methods=["POST"])
def plato_webhook(token: str):
    expected = patient_contacts.webhook_token(INTERNAL_TOKEN)
    if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
        return "not found", 404
    # force: don't depend on Plato's Content-Type header.
    payload = request.get_json(force=True, silent=True)
    db = os.environ.get("PLATO_DB", "gojihealth")
    ids, tokens = patient_contacts.patient_ids(payload, db)
    # appointment:upsert from staff: the confirmation email (confirmations.py).
    appt_ids = confirmations.webhook_appointment_ids(payload, db) \
        if confirmations.enabled() else []
    if not ids and not tokens and not appt_ids:
        return "", 200

    def _work():
        for t in tokens:
            try:
                plato().post("webhook/activate", {"token": t})
                log.info("plato webhook activated")
            except Exception as e:
                log.warning("plato webhook activation failed: %s", e)
        if ids:
            n = patient_contacts.refresh(plato(), bq(), CONTACT_TABLE, ids)
            log.info("plato webhook: %d of %d patient(s) refreshed", n, len(ids))
        if appt_ids:
            n = confirmations.handle_webhook(plato(), bq(), appt_ids)
            log.info("plato webhook: %d confirmation(s) sent for %d appointment(s)",
                     n, len(appt_ids))

    _run_webhook_work(_work)
    return "", 200


def _record_new_patient(patient_id: str, draft: dict) -> None:
    """The patient /internal/book just created, into dim_patient_contact.
    Never fails the booking."""
    try:
        email = str(draft.get("email") or "").strip()
        patient_contacts.upsert(bq(), CONTACT_TABLE, {
            "patient_id": patient_id,
            "full_name": " ".join(str(draft.get("name") or "").split()) or None,
            "phone": str(draft.get("phone") or "").strip() or None,
            "email": email or None})
    except Exception as e:
        log.warning("new patient contact not recorded: %s", e)


def _run_webhook_work(fn) -> None:
    """Start `fn` and wait briefly so it usually finishes inside the request (a
    seam the tests replace to run inline)."""
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    t.join(PLATO_WEBHOOK_WAIT_S)


@app.route("/internal/book", methods=["POST"])
def internal_book():
    """Book on behalf of the WhatsApp assistant.

    Same create_booking as /api/book, minus the browser bot checks (honeypot,
    fill time, Turnstile), which a server can't pass and which the shared token
    replaces. The per-contact daily limit still applies. Email is optional.
    `dry_run: true` runs every check and the fresh availability re-check but
    writes nothing to Plato and sends nothing.

    404 when INTERNAL_TOKEN is unset (fail closed), 403 on a wrong token.
    """
    if not INTERNAL_TOKEN:
        return jsonify({"ok": False, "error": "not found", "code": "not_found"}), 404
    token = request.headers.get("X-Internal-Token", "")
    if not hmac.compare_digest(token.encode(), INTERNAL_TOKEN.encode()):
        return jsonify({"ok": False, "error": "forbidden", "code": "forbidden"}), 403

    draft = request.get_json(silent=True)
    if not isinstance(draft, dict):
        return jsonify({"ok": False, "error": "Expected a JSON object.",
                        "code": "invalid"}), 400
    source = draft.get("source") or "whatsapp"
    if source != "whatsapp":
        return jsonify({"ok": False, "error": "source must be 'whatsapp'.",
                        "code": "invalid"}), 400
    dry_run = draft.get("dry_run", False)
    if not isinstance(dry_run, bool):
        # A string "false" must never turn into a real booking, nor "true" into
        # a silent no-op; refuse anything that isn't a JSON boolean.
        return jsonify({"ok": False, "error": "dry_run must be true or false.",
                        "code": "invalid"}), 400

    sid = _wa_session_id(draft)
    service = draft.get("service")

    def _track(stage, detail):
        if not dry_run:
            _track_async(stage, sid, service, INTERNAL_BOOK_UA, None, detail=detail)

    # No contact cap here: the token gates this route, and the website's
    # rate-limit message sends patients to WhatsApp to book more.
    try:
        pid = str(draft.get("patient_id") or "").strip()
        if pid and (len(pid) > 64 or not pid.replace("-", "").isalnum()):
            return jsonify({"ok": False, "error": "Invalid patient_id.", "code": "invalid"}), 400
        create_patient = draft.get("create_patient", False)
        if not isinstance(create_patient, bool):
            return jsonify({"ok": False, "error": "create_patient must be a boolean.",
                            "code": "invalid"}), 400
        result = create_booking(plato(), draft, email_required=False, dry_run=dry_run,
                                source="whatsapp", patient_id=pid,
                                create_patient=create_patient)
    except BookingError as e:
        status = 409 if e.code == "slot_taken" else 400
        _track("book_error", f"whatsapp_{e.code or 'error'}")
        return jsonify({"ok": False, "error": str(e), "code": e.code}), status
    except Exception:
        log.exception("whatsapp booking failed")
        _track("book_error", "whatsapp_plato_error")
        return jsonify({"ok": False, "error": "Something went wrong.",
                        "code": "plato_error"}), 502

    if not dry_run:
        _hit(*(f"ok:{k}" for k in _contact_keys(draft)))
        mailer.send_admin_booking_email(result, draft)         # best-effort
        _confirm_customer(result, draft, "whatsapp")           # best-effort
        _track("confirmed", "whatsapp")
        if result.get("patient_created"):
            # Plato sends no webhook for API writes, so this one is ours to
            # write (patient_contacts.py). Before we answer: on Cloud Run a
            # thread after the response may stall.
            _record_new_patient(result["patient_id"], draft)
        _notify_wa_agent(result, draft, "whatsapp")            # best-effort, async
    return jsonify({
        "ok": True,
        "reference": result["reference"],
        "clinician_name": result["clinician_name"],
        "service": result["service"],
        "date": result["date"],
        "time": result["time"],
        "dry_run": dry_run,
    })


# BookingError code -> HTTP status for /internal/reschedule (anything else 400).
RESCHEDULE_STATUS = {"not_found": 404, "ambiguous": 409, "late_change": 409,
                     "slot_taken": 409, "unsupported": 409, "plato_error": 502}


def _sgt_now() -> datetime:
    """Naive SGT wall clock (a seam the tests replace)."""
    return datetime.now(SGT).replace(tzinfo=None)


@app.route("/internal/reschedule", methods=["POST"])
def internal_reschedule():
    """Move a patient's existing appointment for the WhatsApp assistant: same
    clinician, same service and length, to a new date/time.

    Body {phone, patient_id?, old_date, old_time, new_date, new_time, dry_run}.
    reschedule_appointment finds the one live appointment at old_date/old_time
    for the patient, refuses a change within 24h of it (late changes go to
    staff), re-checks the new slot fresh under the clinician's lock, then PUTs
    only the new start/end (+ a line on the description). `dry_run: true` does
    all of that except the PUT and sends nothing. A real move emails the clinic
    and fires the booking-confirmed callback. Same token rules as /internal/book.
    """
    if not INTERNAL_TOKEN:
        return jsonify({"ok": False, "error": "not found", "code": "not_found"}), 404
    token = request.headers.get("X-Internal-Token", "")
    if not hmac.compare_digest(token.encode(), INTERNAL_TOKEN.encode()):
        return jsonify({"ok": False, "error": "forbidden", "code": "forbidden"}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "Expected a JSON object.",
                        "code": "invalid"}), 400
    dry_run = body.get("dry_run", False)
    if not isinstance(dry_run, bool):
        return jsonify({"ok": False, "error": "dry_run must be true or false.",
                        "code": "invalid"}), 400
    try:
        result = reschedule_appointment(plato(), body, now=_sgt_now(), dry_run=dry_run)
    except BookingError as e:
        status = RESCHEDULE_STATUS.get(e.code, 400)
        return jsonify({"ok": False, "error": str(e), "code": e.code}), status
    except Exception:
        log.exception("whatsapp reschedule failed")
        return jsonify({"ok": False, "error": "Something went wrong.",
                        "code": "plato_error"}), 502

    if not dry_run:
        log.info("rescheduled %s via WhatsApp assistant", result["reference"])
        mailer.send_admin_reschedule_email(result, body)  # best-effort
        if confirmations.enabled():  # the "moved" email; API writes fire no webhook
            confirmations.on_reschedule(plato(), bq(), result)
        _notify_wa_agent(result, body, "whatsapp")         # best-effort, async
    return jsonify({
        "ok": True,
        "dry_run": dry_run,
        "reference": result["reference"],
        "clinician_name": result["clinician_name"],
        "service": result["service"],
        "old_date": result["old_date"],
        "old_time": result["old_time"],
        "new_date": result["new_date"],
        "new_time": result["new_time"],
    })


# BookingError code -> HTTP status for /internal/confirm (anything else 400).
CONFIRM_STATUS = {"not_found": 404, "past": 409, "plato_error": 502}


@app.route("/internal/confirm", methods=["POST"])
def internal_confirm():
    """Mark an appointment Confirmed in Plato for the WhatsApp assistant, when a
    patient taps Confirm on the 48-hour reminder. Body {appointment_id, phone,
    dry_run}. confirm_appointment checks the number owns the appointment. Same
    token rules as /internal/book. The patient's Confirm link in our emails sets
    the same Plato status, so the reminder and confirmation emails stop asking
    once either is used."""
    if not INTERNAL_TOKEN:
        return jsonify({"ok": False, "error": "not found", "code": "not_found"}), 404
    token = request.headers.get("X-Internal-Token", "")
    if not hmac.compare_digest(token.encode(), INTERNAL_TOKEN.encode()):
        return jsonify({"ok": False, "error": "forbidden", "code": "forbidden"}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "Expected a JSON object.",
                        "code": "invalid"}), 400
    dry_run = body.get("dry_run", False)
    if not isinstance(dry_run, bool):
        return jsonify({"ok": False, "error": "dry_run must be true or false.",
                        "code": "invalid"}), 400
    try:
        result = confirm_appointment(plato(), body, now=_sgt_now(), dry_run=dry_run)
    except BookingError as e:
        return jsonify({"ok": False, "error": str(e), "code": e.code}), \
            CONFIRM_STATUS.get(e.code, 400)
    except Exception:
        log.exception("whatsapp confirm failed")
        return jsonify({"ok": False, "error": "Something went wrong.",
                        "code": "plato_error"}), 502
    log.info("confirmed %s via WhatsApp reminder (already=%s, dry_run=%s)",
             result["reference"], result["already"], dry_run)
    return jsonify(result)


@app.route("/internal/cancel", methods=["POST"])
def internal_cancel():
    """Cancel a patient's existing appointment for the WhatsApp assistant.

    Body {phone, patient_id?, date, time, dry_run}. cancel_appointment finds the
    one live appointment at date/time for the patient, refuses one within 24h
    (late cancellations go to staff, who apply the fee policy) and home visits,
    then deletes it in Plato. `dry_run: true` does all of that except the
    delete and sends nothing. A real cancel emails the clinic. Same token rules
    as /internal/book; same status codes as /internal/reschedule.
    """
    if not INTERNAL_TOKEN:
        return jsonify({"ok": False, "error": "not found", "code": "not_found"}), 404
    token = request.headers.get("X-Internal-Token", "")
    if not hmac.compare_digest(token.encode(), INTERNAL_TOKEN.encode()):
        return jsonify({"ok": False, "error": "forbidden", "code": "forbidden"}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"ok": False, "error": "Expected a JSON object.",
                        "code": "invalid"}), 400
    dry_run = body.get("dry_run", False)
    if not isinstance(dry_run, bool):
        return jsonify({"ok": False, "error": "dry_run must be true or false.",
                        "code": "invalid"}), 400
    try:
        result = cancel_appointment(plato(), body, now=_sgt_now(), dry_run=dry_run)
    except BookingError as e:
        status = RESCHEDULE_STATUS.get(e.code, 400)
        return jsonify({"ok": False, "error": str(e), "code": e.code}), status
    except Exception:
        log.exception("whatsapp cancel failed")
        return jsonify({"ok": False, "error": "Something went wrong.",
                        "code": "plato_error"}), 502

    if not dry_run:
        log.info("cancelled %s via WhatsApp assistant", result["reference"])
        mailer.send_admin_cancel_email(result, body)  # best-effort
    return jsonify({
        "ok": True,
        "dry_run": dry_run,
        "reference": result["reference"],
        "clinician_name": result["clinician_name"],
        "service": result["service"],
        "date": result["date"],
        "time": result["time"],
    })


@app.route("/api/track", methods=["POST", "OPTIONS"])
def track():
    if request.method == "OPTIONS":
        return "", 204
    data = request.get_json(silent=True) or {}
    if data.get("stage") not in CLIENT_STAGES:
        return "", 204   # server-only or unknown stage: drop silently
    _track_async(data.get("stage"), data.get("session_id"), data.get("service"),
                 request.headers.get("User-Agent"), request.headers.get("Referer"),
                 detail=data.get("detail"), attribution=data.get("attribution"))
    return "", 204


@app.route("/api/web-event", methods=["POST", "OPTIONS"])
def web_event():
    """Landing beacon from the site (BaseLayout): one row per session_start /
    page_view capturing arrival attribution, plus a page_engagement row on exit
    carrying dwell_ms / scroll_pct. Fire-and-forget; always 204."""
    if request.method == "OPTIONS":
        return "", 204
    data = request.get_json(silent=True) or {}
    _record_web_event_async(data, request.headers.get("User-Agent"),
                            request.headers.get("Referer"))
    return "", 204


def _track_async(stage, session_id, service, user_agent, referer,
                 detail=None, attribution=None) -> None:
    """Fire-and-forget funnel event (mirrors the dashboard's _record_link_click).

    `detail` carries context for stuck events (a book_error code, or the date
    with no availability). `attribution` is the first-touch blob from the landing
    beacon (visitor_id / utm_* / gclid / go_click_id) so a confirmed booking can
    be traced back to how the visitor arrived; only known keys are copied."""
    if not stage or stage not in VALID_STAGES or not session_id:
        return
    row = {
        "event_id": str(uuid.uuid4()),
        "session_id": str(session_id)[:64],
        "stage": stage,
        "service": (service or None),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "user_agent": ((user_agent or "")[:512] or None),
        "referer": ((referer or "")[:512] or None),
        "detail": ((str(detail)[:256]) if detail else None),
    }
    if attribution:
        for k in ATTRIB_KEYS:
            v = attribution.get(k)
            if v:
                row[k] = str(v)[:256]

    def _insert():
        try:
            errors = bq().insert_rows_json(FUNNEL_TABLE, [row])
            if errors:
                log.warning("funnel insert returned errors: %s", errors)
        except Exception as e:
            log.warning("funnel event not recorded (stage=%s): %s", stage, e)

    threading.Thread(target=_insert, daemon=True).start()


def web_event_row(data, user_agent, referer) -> dict:
    """Build the marts.web_session_events row for a beacon payload.

    Pure (bar the uuid/clock) so the coercion rules are unit-testable: the
    endpoint is public and unauthenticated, so every value here is untrusted.

    `referer` must be the visitor's `document.referrer` (the body's `referrer`),
    never the HTTP Referer header: the beacon is a cross-origin fetch from our
    own page, so the header is always gojiphysio.com and every arrival looked
    like a self-referral (Jul–Oct 2026). An empty body value is a real Direct.
    The header is only a fallback for a payload with no `referrer` key at all.
    """
    body_ref = data.get("referrer")
    ref = body_ref if body_ref is not None else referer
    row = {
        "event_id": str(uuid.uuid4()),
        "event_type": str(data.get("event_type") or "page_view")[:32],
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "user_agent": ((user_agent or "")[:512] or None),
        "referer": ((str(ref or ""))[:512] or None),
    }
    # Copy known string fields when present (keeps the row tidy; unknown keys
    # from a future beacon version are simply ignored).
    for k in ("visitor_id", "session_id", "utm_source", "utm_medium",
              "utm_campaign", "utm_content", "utm_term", "gclid", "fbclid",
              "landing_path", "go_click_id"):
        v = data.get(k)
        if v:
            row[k] = str(v)[:512]
    # Engagement metrics (page_engagement rows). Coerced and clamped: a
    # malformed or hostile payload must not poison the column. Checked against
    # None rather than falsiness — scroll_pct = 0 (landed, never scrolled) is
    # exactly the signal we're here to measure.
    for k, hi in (("dwell_ms", 86_400_000), ("scroll_pct", 100)):
        v = data.get(k)
        if v is None:
            continue
        try:
            row[k] = max(0, min(int(v), hi))
        except (TypeError, ValueError):
            pass  # ignore junk; the rest of the row is still worth writing
    return row


def _record_web_event_async(data, user_agent, referer) -> None:
    """Fire-and-forget landing-beacon event → marts.web_session_events. This is
    the top of the funnel: how the visitor arrived (utm_*, gclid, referer,
    landing_path) plus the go-link click_id passthrough (cid) for the exact
    origin→booking join. A page_engagement event additionally carries dwell_ms /
    scroll_pct, which separate a bounce from a read. Best-effort; never blocks
    the page."""
    row = web_event_row(data, user_agent, referer)
    event_type = row["event_type"]

    def _insert():
        try:
            errors = bq().insert_rows_json(WEB_EVENT_TABLE, [row])
            if errors:
                log.warning("web event insert returned errors: %s", errors)
        except Exception as e:
            log.warning("web event not recorded (%s): %s", event_type, e)

    threading.Thread(target=_insert, daemon=True).start()
