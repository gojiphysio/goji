"""
Booking-notification emails — best-effort, never break a booking.

Sent via Gmail SMTP as hello@gojiphysio.com (Google Workspace) using an app
password from Secret Manager:
  - send_admin_booking_email:    internal heads-up to the clinic (hello@).
  - send_customer_booking_email: confirmation to the person who booked.
  - send_admin_shop_email / send_customer_shop_email: paid website-shop order,
    to the clinic and the buyer's order confirmation.
  - send_admin_reschedule_email: clinic notice when the WhatsApp assistant
    moves an appointment.

The customer also gets Plato's own confirmation (connect:true). We send our own
too so the confirmation is guaranteed and on-brand, independent of Plato's
template. If SMTP isn't configured or a send fails, we log and move on — the
booking has already succeeded.
"""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
from html import escape
from datetime import date, datetime
from email.message import EmailMessage
from email.utils import formataddr

log = logging.getLogger("booking.mailer")

SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "hello@gojiphysio.com")
SMTP_PASS = os.environ.get("GMAIL_APP_PASSWORD")  # Secret Manager
ADMIN_TO = os.environ.get("BOOKING_ADMIN_EMAIL", "hello@gojiphysio.com")
FROM_NAME = os.environ.get("BOOKING_FROM_NAME", "Goji Physiotherapy")
# Tracked WhatsApp CTA (goes through the go.gojiphysio.com redirector).
WHATSAPP_LINK = os.environ.get("BOOKING_WA_LINK", "https://go.gojiphysio.com/web-wa")
# Clinic Google Maps listing, included in the confirmation for easy directions.
MAPS_LINK = os.environ.get("BOOKING_MAPS_LINK", "https://maps.app.goo.gl/Mm3eYLNMUwwx8USv8")


def _send(msg: EmailMessage, what: str, ref: str | None) -> None:
    """Send one message over Gmail SMTP; swallow + log any failure."""
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)
    log.info("%s email sent (ref %s)", what, ref)


def _row(label: str, value) -> str:
    """One aligned 'Label:   value' line for the plain-text booking emails."""
    return f"{label + ':':<19}{value}"


def _clinician_pairs(result: dict) -> list[tuple[str, str]]:
    """Two clear rows: what the customer selected vs. who they were matched to.
    Both are shown even when identical (an explicit clinician was requested)."""
    return [
        ("Your selection", result.get("clinician_requested")
         or result.get("clinician_name")),
        ("Clinician matched", result["clinician_name"]),
    ]


def _clinician_lines(result: dict) -> list[str]:
    return [_row(label, value) for label, value in _clinician_pairs(result)]


POLICY_LINK = "https://www.gojiphysio.com/policies/#appointments"


def _html_body(greeting: str, intro: str, details: list[tuple[str, str]],
               wa_intro: str, signoff: list[str]) -> str:
    """HTML twin of the plain-text confirmation. The details sit in a table so the
    values line up in any client (space-padding only aligns in a monospace font)."""
    rows = "".join(
        f'<tr><td style="padding:2px 16px 2px 0;vertical-align:top;white-space:nowrap">'
        f'{escape(label)}</td><td style="padding:2px 0;vertical-align:top">'
        f'{escape(str(value))}</td></tr>'
        for label, value in details)
    wa = escape(WHATSAPP_LINK)
    maps = escape(MAPS_LINK)
    sign = "<br>".join(escape(line) for line in signoff)
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;'
        'line-height:1.5;color:#222">'
        f"<p>{escape(greeting)}</p><p>{escape(intro)}</p>"
        f'<table role="presentation" cellspacing="0" cellpadding="0" '
        f'style="border-collapse:collapse;font-size:14px">{rows}</table>'
        f'<p>{escape(wa_intro)}<br><a href="{wa}">{wa}</a></p>'
        f'<p>Please give us at least 24 hours\' notice: see our '
        f'<a href="{POLICY_LINK}">Appointment &amp; Cancellation Policy</a>.</p>'
        f"<p>See you soon,<br>{sign}<br>"
        f'Find us on Google Maps: <a href="{maps}">{maps}</a></p></div>')


def _fmt_when(date_str: str, time_str: str) -> str:
    """'2026-07-15' + '09:00' -> 'Wednesday, 15 July 2026 at 9:00 am'."""
    try:
        d = date.fromisoformat(date_str)
        t = datetime.strptime(time_str, "%H:%M")
    except (ValueError, TypeError):
        return f"{date_str} {time_str}"
    hour12 = t.hour % 12 or 12
    ampm = "am" if t.hour < 12 else "pm"
    day = d.strftime("%A, %-d %B %Y")
    return f"{day} at {hour12}:{t.minute:02d} {ampm}"


def send_admin_booking_email(result: dict, draft: dict) -> None:
    if not SMTP_PASS:
        log.info("SMTP not configured (no GMAIL_APP_PASSWORD); skipping admin email")
        return
    try:
        where = "Home visit" if result.get("home") else "In-clinic"
        via_wa = result.get("source") == "whatsapp"
        has_email = bool((draft.get("email") or "").strip())
        msg = EmailMessage()
        msg["Subject"] = (f"New {'WhatsApp' if via_wa else 'website'} booking — "
                          f"{result['service']} ({result['date']} {result['time']})")
        msg["From"] = SMTP_USER
        msg["To"] = ADMIN_TO
        # CC the matched clinician so the assigned physio sees their own booking.
        cc = result.get("clinician_email")
        if cc:
            msg["Cc"] = cc
        lines = [
            ("Booked via WhatsApp assistant." if via_wa
             else "A new booking came in via the website:"),
            "",
            _row("Service", result['service']),
        ]
        if result.get("physio_focus"):
            lines.append(_row("Type", result['physio_focus']))
        lines += [
            _row("When", f"{result['date']} {result['time']} (SGT)"),
            _row("Where", where),
            *_clinician_lines(result),
            _row("Name", draft.get('name')),
            _row("Phone", draft.get('phone')),
            _row("Email", draft.get('email') if has_email else "(none given)"),
        ]
        if result.get("home"):
            lines.append(_row("Address", draft.get('address')))
        if (draft.get("notes") or "").strip():
            lines.append(_row("Condition", draft.get('notes').strip()))
        if has_email:
            sent = "The customer has been sent Plato's confirmation."
        else:
            sent = ("No email was given, so Plato sent no confirmation; the "
                    "assistant confirmed the booking in the WhatsApp chat.")
        lines += [_row("Reference", result['reference']), "",
                  f"{sent} Changes and cancellations are handled over WhatsApp."]
        msg.set_content("\n".join(lines))
        _send(msg, "admin booking", result.get("reference"))
    except Exception as e:
        log.warning("admin booking email failed: %s", e)


def send_admin_shop_email(order: dict, fulfilment_lines: list[str]) -> bool:
    """Paid website-shop order -> the clinic. Returns True only if it was sent,
    so the caller can mark the payment as notified exactly once."""
    if not SMTP_PASS:
        log.info("SMTP not configured (no GMAIL_APP_PASSWORD); skipping shop email")
        return False
    try:
        f = order.get("fulfilment") or {}
        how = {"pickup": "Pick up", "delivery": "Delivery"}.get(f.get("method"), "No physical items")
        if f.get("collect"):
            how = "Delivery + pick up"
        test = "" if order.get("livemode") else "[TEST] "
        msg = EmailMessage()
        msg["Subject"] = f"{test}New shop order: {how}, ${order['total']:.2f}"
        msg["From"] = SMTP_USER
        msg["To"] = ADMIN_TO
        lines = ["A website shop order has been paid.", ""]
        lines += [_row(f"{i['qty']} x", f"{i['name']}  ${i['amount']:.2f}") for i in order["items"]]
        lines += [_row("Total", f"${order['total']:.2f}"), "",
                  _row("Buyer", order.get("name")), _row("Mobile", order.get("phone")),
                  _row("Email", order.get("email"))]
        if order.get("attendee"):
            lines.append(_row("Voucher for", order["attendee"]))
        lines += ["", *fulfilment_lines]
        lines += ["", _row("Stripe", order["session_id"]), "",
                  ("Physical items: ready or delivered within 3-5 working days; WhatsApp the buyer "
                   "when a pick-up is ready." if f else
                   "WhatsApp the buyer within 3–5 working days to arrange their purchase.")]
        if f and order.get("order_type") == "mixed":
            lines.append("Services in this order: WhatsApp the buyer within 3–5 working days.")
        msg.set_content("\n".join(lines))
        _send(msg, "admin shop", order["session_id"])
        return True
    except Exception as e:
        log.warning("admin shop email failed: %s", e)
        return False


SHOP_POLICY_LINK = "https://www.gojiphysio.com/policies/#shop"


def send_customer_shop_email(order: dict, ref: str, next_steps: list[str]) -> bool:
    """Order confirmation to the buyer of a paid website-shop order. Returns True
    only if it was sent, so the caller can flag the payment exactly once."""
    to = (order.get("email") or "").strip()
    if not SMTP_PASS:
        log.info("SMTP not configured (no GMAIL_APP_PASSWORD); skipping customer shop email")
        return False
    if not to:
        return False
    try:
        name = (order.get("name") or "there").split()[0]
        test = "" if order.get("livemode") else "[TEST] "
        msg = EmailMessage()
        msg["Subject"] = f"{test}Your Goji order {ref} is confirmed"
        msg["From"] = formataddr((FROM_NAME, SMTP_USER))
        msg["To"] = to
        msg["Reply-To"] = SMTP_USER
        greeting = f"Hi {name},"
        intro = "Thank you for shopping with Goji! Your payment is confirmed. Here's your order:"
        details = [(f"{i['qty']} x {i['name']}", f"${i['amount']:.2f}") for i in order["items"]]
        details += [("Total paid", f"${order['total']:.2f}"), ("Order reference", ref)]
        if order.get("attendee"):
            details.append(("Voucher for", order["attendee"]))
        f = order.get("fulfilment") or {}
        if f.get("method") == "pickup":
            details.append(("Collection", "Goji, Lentor Modern"))
        elif f.get("method") == "delivery":
            addr = ", ".join(x for x in (f.get("street"), f.get("unit") and f"#{f['unit'].lstrip('#')}",
                                         f.get("postal") and f"Singapore {f['postal']}") if x)
            details += [("Deliver to", f.get("recipient_name") or ""), ("Address", addr)]
            if f.get("collect"):
                details.append(("Collect at Goji", ", ".join(f["collect"])))
        if order.get("gift_message"):
            details.append(("Gift message", order["gift_message"]))
        wa_intro = "Questions about your order? Reply to this email or message us on WhatsApp:"
        signoff = ["The Goji Physiotherapy team",
                   "1 Lentor Central, #01-13, Lentor Modern, Singapore 788887"]
        lines = [greeting, "", intro, "",
                 *(_row(a, b) if len(a) < 18 else f"{a}: {b}" for a, b in details), ""]
        lines += [*next_steps, "", wa_intro, f"  {WHATSAPP_LINK}", "",
                  f"Our Shop & Purchase Policy: {SHOP_POLICY_LINK}", "",
                  "Thank you,", *signoff]
        msg.set_content("\n".join(lines))
        rows = "".join(
            f'<tr><td style="padding:2px 16px 2px 0;vertical-align:top">{escape(a)}</td>'
            f'<td style="padding:2px 0;vertical-align:top">{escape(b)}</td></tr>'
            for a, b in details)
        wa = escape(WHATSAPP_LINK)
        html = (
            '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;'
            'line-height:1.5;color:#222">'
            f"<p>{escape(greeting)}</p><p>{escape(intro)}</p>"
            '<table role="presentation" cellspacing="0" cellpadding="0" '
            f'style="border-collapse:collapse;font-size:14px">{rows}</table>'
            + "".join(f"<p>{escape(x)}</p>" for x in next_steps)
            + f'<p>{escape(wa_intro)}<br><a href="{wa}">{wa}</a></p>'
            f'<p>Our <a href="{SHOP_POLICY_LINK}">Shop &amp; Purchase Policy</a>.</p>'
            f"<p>Thank you,<br>{'<br>'.join(escape(x) for x in signoff)}</p></div>")
        msg.add_alternative(html, subtype="html")
        _send(msg, "customer shop", order["session_id"])
        return True
    except Exception as e:
        log.warning("customer shop email failed: %s", e)
        return False


def send_admin_reschedule_email(result: dict, req: dict) -> None:
    """Short clinic notice that the WhatsApp assistant moved an appointment, so
    there's a record outside Plato. Best-effort, like the booking email."""
    if not SMTP_PASS:
        log.info("SMTP not configured (no GMAIL_APP_PASSWORD); skipping reschedule email")
        return
    try:
        old = f"{result['old_date']} {result['old_time']}"
        new = f"{result['new_date']} {result['new_time']}"
        msg = EmailMessage()
        who = result.get("patient_name") or ""
        msg["Subject"] = (f"Rescheduled via WhatsApp assistant — {who + ', ' if who else ''}"
                          f"{result['service']} ({old} → {new})")
        msg["From"] = SMTP_USER
        msg["To"] = ADMIN_TO
        cc = result.get("clinician_email")
        if cc:
            msg["Cc"] = cc
        lines = [
            "Rescheduled via WhatsApp assistant.",
            "",
            _row("Patient", result.get("patient_name") or "(not on the appointment)"),
            _row("Service", result["service"]),
            _row("Clinician", result["clinician_name"]),
            _row("Was", f"{old} (SGT)"),
            _row("Now", f"{new} (SGT)"),
            _row("Phone", req.get("phone")),
            _row("Reference", result["reference"]),
            "",
            "Same clinician, service and length; only the time changed in Plato.",
        ]
        msg.set_content("\n".join(lines))
        _send(msg, "admin reschedule", result.get("reference"))
    except Exception as e:
        log.warning("admin reschedule email failed: %s", e)


def send_admin_cancel_email(result: dict, req: dict) -> None:
    """Short clinic notice that the WhatsApp assistant cancelled an appointment.
    Plato keeps no record of a deleted appointment, so this email is the
    record. Best-effort, like the booking email."""
    if not SMTP_PASS:
        log.info("SMTP not configured (no GMAIL_APP_PASSWORD); skipping cancel email")
        return
    try:
        when = f"{result['date']} {result['time']}"
        msg = EmailMessage()
        who = result.get("patient_name") or ""
        msg["Subject"] = (f"Cancelled via WhatsApp assistant — {who + ', ' if who else ''}"
                          f"{result['service']} ({when})")
        msg["From"] = SMTP_USER
        msg["To"] = ADMIN_TO
        cc = result.get("clinician_email")
        if cc:
            msg["Cc"] = cc
        lines = [
            "Cancelled via WhatsApp assistant (24 hours' notice or more, so no fee).",
            "",
            _row("Patient", result.get("patient_name") or "(not on the appointment)"),
            _row("Service", result["service"]),
            _row("Clinician", result["clinician_name"]),
            _row("Was", f"{when} (SGT)"),
            _row("Phone", req.get("phone")),
            _row("Reference", result["reference"]),
            "",
            "The appointment was deleted in Plato; the slot is free again.",
        ]
        msg.set_content("\n".join(lines))
        _send(msg, "admin cancel", result.get("reference"))
    except Exception as e:
        log.warning("admin cancel email failed: %s", e)


def send_customer_booking_email(result: dict, draft: dict) -> None:
    """Confirmation to the person who booked. Best-effort; HTML (aligned table) with a plain-text fallback."""
    to = (draft.get("email") or "").strip()
    if not SMTP_PASS:
        log.info("SMTP not configured (no GMAIL_APP_PASSWORD); skipping customer email")
        return
    if not to:
        log.warning("no customer email on booking %s; skipping", result.get("reference"))
        return
    try:
        name = (draft.get("name") or "there").split()[0]
        where = "Home visit" if result.get("home") else "In-clinic at Goji Physiotherapy, Lentor Modern"
        when = _fmt_when(result.get("date", ""), result.get("time", ""))
        msg = EmailMessage()
        msg["Subject"] = f"Your Goji Physiotherapy booking - {when}"
        msg["From"] = formataddr((FROM_NAME, SMTP_USER))
        msg["To"] = to
        msg["Reply-To"] = SMTP_USER
        greeting = f"Hi {name},"
        intro = ("Thanks for booking with Goji Physiotherapy. We've received your "
                 "request and here are the details:")
        wa_intro = ("To change or cancel, message us on WhatsApp. That's where we "
                    "handle all changes and cancellations:")
        signoff = ["The Goji Physiotherapy team",
                   "1 Lentor Central, #01-13, Lentor Modern, Singapore 788887"]
        details = [("Service", result['service'])]
        if result.get("physio_focus"):
            details.append(("Type", result['physio_focus']))
        details += [
            ("When", f"{when} (Singapore time)"),
            ("Where", where),
            *_clinician_pairs(result),
        ]
        if result.get("home") and draft.get("address"):
            details.append(("Address", draft.get('address')))
        if (draft.get("notes") or "").strip():
            details.append(("Remarks", draft.get('notes').strip()))
        details.append(("Reference", result['reference']))
        lines = [
            greeting, "", intro, "",
            *(_row(label, value) for label, value in details),
            "",
            wa_intro,
            f"  {WHATSAPP_LINK}",
            "",
            "Please give us at least 24 hours' notice: see our Appointment & "
            f"Cancellation Policy at {POLICY_LINK}",
            "",
            "See you soon,",
            *signoff,
            f"Find us on Google Maps: {MAPS_LINK}",
        ]
        msg.set_content("\n".join(lines))
        msg.add_alternative(
            _html_body(greeting, intro, details, wa_intro, signoff), subtype="html")
        _send(msg, "customer booking", result.get("reference"))
    except Exception as e:
        log.warning("customer booking email failed: %s", e)
