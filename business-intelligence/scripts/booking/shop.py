"""
Website shop fulfilment: a paid Stripe Checkout Session becomes a finalised
Plato invoice, so online sales sit in Plato beside in-clinic ones (one patient
record, one revenue ledger for the dashboards and the Cash Book P&L).

    /shop cart -> POST /api/shop/checkout -> Stripe Checkout (all cart lines)
      -> /shop/thanks/?session_id=cs_...
      thanks page -> POST /api/shop/confirm      } both call fulfil(); the
      Stripe      -> POST /api/stripe/webhook    } first one wins, once

fulfil() always re-reads the session from Stripe, so nothing a browser sends is
trusted. It is idempotent: the Plato invoice id is written to the PaymentIntent's
metadata (`plato_invoice_id`) and checked first, under a per-session lock (the
service runs one instance, one worker).

Plato mapping (POST /invoice, items_others if any, /invoice/payment, /finalize):
  - patient: matched on phone, then email; created if neither matches.
  - items: a Stripe Product with metadata `plato_item` (set from catalog.json by
    scripts/shop/stripe_catalog.py) bills that Plato inventory item; one without
    it is billed as a named "other" line at the paid price.
  - payment: mode SHOP_PLATO_PAYMENT_MODE ("Stripe"), ref = PaymentIntent id.

Fulfilment (cart checkouts): an order with physical items (socks, gift box)
must pick Pick Up or Delivery on the site before Stripe. Delivery is free and
only offered when the cart holds a DELIVERABLE_KEYS item (the gift box); any
other physical item in that order is collected in clinic. The choice,
recipient, address, instructions and any gift message ride on the Checkout
Session's metadata (validated in fulfilment_meta), so they come back with the
paid session and go on the Plato invoice notes and the team email. The team
email is sent once per payment (PaymentIntent metadata `goji_notified`), and so
is the buyer's order confirmation email (`goji_customer_notified`).

Safety switches (env):
  SHOP_PLATO_DRY_RUN  default "1": read Plato, log every write, write nothing.
  SHOP_TEST_PATIENT   name of the Plato patient every test-mode (livemode=false)
                      order is billed to, whatever the buyer typed. Default
                      "ZZ Goji Shop Test".
  SHOP_PLATO_DOCTOR   Plato requires a doctor code on every invoice ("Invalid
                      payload" without one, verified 2026-11-05); it decides whose
                      revenue the sale counts as. Required for real writes.
  SHOP_PLATO_LOCATION default "SG", the clinic's only location.
  SHOP_SANDBOX        "1" on the review sandbox (goji-shop-sandbox): refuses any
                      Stripe key that isn't sk_test_, and never calls Plato (not
                      even reads), so reviewers can't touch clinic data or eat
                      into Plato's shared rate limit.

Verified against live Plato 2026-11-05 (test invoices #1231, #1232): payment
mode "Stripe" is accepted; `remarks` is silently dropped, `notes` is kept; and an
unknown doctor code is NOT rejected but silently replaced with a clinician (it
billed #1232 to PCN), so the doctor is read back and checked after every create.
The Online Shop doctor is code SHP (#1233 kept it).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

from . import mailer

log = logging.getLogger("booking.shop")

STRIPE_API = "https://api.stripe.com/v1"
SGT = timezone(timedelta(hours=8))
PAYMENT_MODE = os.environ.get("SHOP_PLATO_PAYMENT_MODE", "Stripe")
TEST_PATIENT = os.environ.get("SHOP_TEST_PATIENT", "ZZ Goji Shop Test")
WEBHOOK_TOLERANCE_S = 300
PRICE_CACHE_S = 300
MAX_QTY = 10
VOUCHER_MIN, VOUCHER_MAX = 50, 2000  # SGD, same bounds as the voucher Payment Link
# Physical items get a fulfilment step; everything else (sessions, vouchers) is a service.
PHYSICAL_PREFIXES = ("socks-", "gift-box-")
GIFT_KEYS = {"gift-box-postpartum"}          # these carts may add a gift message
DELIVERABLE_KEYS = {"gift-box-postpartum"}   # only these may be delivered (free)
DELIVERY_KEY = "delivery"                    # fee line on orders before Dec 2026
# Footer under Stripe's Pay button, by what the order holds.
SUBMIT_MESSAGES = {
    "physical": "Orders are fulfilled within 3–5 working days upon successful payment.",
    "service": "We'll be in touch via WhatsApp within 3–5 working days to arrange your purchase.",
    "mixed": ("We'll be in touch via WhatsApp within 3–5 working days regarding your purchased "
              "services. Physical products are fulfilled within 3–5 working days."),
}
# The Shop & Purchase Policy (/policies/#shop); linked from the Pay-button footer.
# SHOP_POLICY_URL overrides it (empty string drops the link).
POLICY_URL = os.environ.get("SHOP_POLICY_URL", "https://www.gojiphysio.com/policies/#shop").strip()
# Stripe's own "I agree" tick box. Needs the policy URL saved as the Terms of
# service URL in the Stripe Dashboard (Settings > Business > Public details)
# first, or Stripe rejects every Checkout Session: so it is off until
# SHOP_STRIPE_TOS=1 is set on the service.
def tos_required() -> bool:
    return os.environ.get("SHOP_STRIPE_TOS", "").lower() in ("1", "true", "yes")
MAX_GIFT_MESSAGE = 300
_price_cache: tuple[float, dict] | None = None

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class ShopError(Exception):
    def __init__(self, msg: str, code: str = "error"):
        super().__init__(msg)
        self.code = code


def sandbox() -> bool:
    return os.environ.get("SHOP_SANDBOX", "").lower() in ("1", "true", "yes")


def dry_run() -> bool:
    if sandbox():
        return True
    return os.environ.get("SHOP_PLATO_DRY_RUN", "1").lower() not in ("0", "false", "no")


# --- Stripe -----------------------------------------------------------------

class StripeClient:
    def __init__(self, key: str | None = None, timeout: int = 15):
        key = key or os.environ.get("STRIPE_API_KEY")
        if not key:
            raise ShopError("STRIPE_API_KEY not set", "config")
        if sandbox() and not key.startswith(("sk_test_", "rk_test_")):
            raise ShopError("sandbox refuses a live Stripe key", "config")
        self.s = requests.Session()
        self.s.auth = (key, "")
        self.timeout = timeout

    def session(self, session_id: str) -> dict:
        r = self.s.get(f"{STRIPE_API}/checkout/sessions/{session_id}",
                       params=[("expand[]", "line_items.data.price.product"),
                               ("expand[]", "payment_intent")],
                       timeout=self.timeout)
        if r.status_code == 404:
            raise ShopError("unknown checkout session", "not_found")
        r.raise_for_status()
        return r.json()

    def prices(self) -> dict[str, dict]:
        """goji key -> its current fixed Price (from the products stripe_catalog.py
        syncs). Cached briefly: the cart prices from Stripe, never the browser."""
        global _price_cache
        if _price_cache and time.monotonic() - _price_cache[0] < PRICE_CACHE_S:
            return _price_cache[1]
        out: dict[str, dict] = {}
        params: list[tuple[str, str]] = [("active", "true"), ("limit", "100"), ("expand[]", "data.product")]
        while True:
            r = self.s.get(f"{STRIPE_API}/prices", params=params, timeout=self.timeout)
            r.raise_for_status()
            page = r.json()
            for pr in page["data"]:
                prod = pr.get("product") or {}
                key = (prod.get("metadata") or {}).get("goji_key") if isinstance(prod, dict) else None
                # Stripe lists newest first: the first fixed price per key is current
                # (an old price stays active after an amount change).
                if key and prod.get("active", True) and pr.get("unit_amount") is not None \
                        and pr.get("currency") == "sgd" and not (out.get(key) or {}).get("price"):
                    out[key] = {"price": pr["id"], "amount": pr["unit_amount"], "product": prod["id"],
                                "name": prod.get("name"),
                                "plato_item": (prod.get("metadata") or {}).get("plato_item")}
                elif key and prod.get("active", True) and pr.get("custom_unit_amount"):
                    out.setdefault(key, {"price": None, "amount": None, "product": prod["id"],
                                         "name": prod.get("name"),
                                         "plato_item": (prod.get("metadata") or {}).get("plato_item")})
            if not page.get("has_more"):
                break
            params = [p for p in params if p[0] != "starting_after"] + [("starting_after", page["data"][-1]["id"])]
        _price_cache = (time.monotonic(), out)
        return out

    def create_session(self, params: list[tuple[str, str]]) -> dict:
        r = self.s.post(f"{STRIPE_API}/checkout/sessions", data=params, timeout=self.timeout)
        if r.status_code >= 400:
            raise ShopError(f"Stripe checkout create failed: {r.text[:300]}", "stripe")
        return r.json()

    def tag_payment(self, payment_intent_id: str, invoice_id: str) -> None:
        self.tag(payment_intent_id, {"plato_invoice_id": invoice_id})

    def tag(self, payment_intent_id: str, meta: dict[str, str]) -> None:
        r = self.s.post(f"{STRIPE_API}/payment_intents/{payment_intent_id}",
                        data={f"metadata[{k}]": v for k, v in meta.items()},
                        timeout=self.timeout)
        r.raise_for_status()


def verify_webhook(payload: bytes, sig_header: str, secret: str,
                   now: float | None = None) -> bool:
    """Stripe-Signature check (t=..., v1=...), HMAC-SHA256 over "t.payload"."""
    pairs = [p.split("=", 1) for p in (sig_header or "").split(",") if "=" in p]
    t = next((v for k, v in pairs if k == "t"), None)
    sigs = [v for k, v in pairs if k == "v1"]
    if not t or not sigs:
        return False
    if abs((now or time.time()) - int(t)) > WEBHOOK_TOLERANCE_S:
        return False
    expected = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in sigs)


# --- Mapping ----------------------------------------------------------------

def local_phone(phone: str | None) -> str:
    """+65 9123 4567 -> 91234567 (how the clinic keys patients in Plato)."""
    digits = re.sub(r"\D", "", phone or "")
    return digits[2:] if digits.startswith("65") and len(digits) == 10 else digits


def order_from_session(sess: dict) -> dict:
    if sess.get("mode") != "payment":
        raise ShopError("not a payment session", "unsupported")
    pi = sess.get("payment_intent") or {}
    if isinstance(pi, str):
        pi = {"id": pi, "metadata": {}}
    cust = sess.get("customer_details") or {}
    meta = sess.get("metadata") or {}
    collected = ((sess.get("collected_information") or {}).get("individual_name") or "").strip()
    fields = {f.get("key"): (f.get("text") or {}).get("value")
              for f in sess.get("custom_fields") or []}
    items = []
    for li in (sess.get("line_items") or {}).get("data", []):
        price = li.get("price") or {}
        product = price.get("product") or {}
        pmeta = product.get("metadata") or {} if isinstance(product, dict) else {}
        items.append({
            "name": li.get("description") or (product.get("name") if isinstance(product, dict) else ""),
            "qty": li.get("quantity") or 1,
            "amount": (li.get("amount_total") or 0) / 100,
            "plato_item": pmeta.get("plato_item") or None,
            "key": pmeta.get("goji_key") or price.get("lookup_key"),
        })
    name = collected or cust.get("name") or ""
    phone = local_phone(cust.get("phone"))
    keys = [i["key"] or "" for i in items if i["key"] != DELIVERY_KEY]
    otype = meta.get("order_type") or order_type(keys)
    fulfilment = None
    if otype in ("physical", "mixed"):
        method = meta.get("fulfilment") or "pickup"   # Payment Link orders: collect in clinic
        fulfilment = {"method": method}
        if method == "delivery":
            to_buyer = meta.get("recipient_is_buyer") == "1"
            fulfilment.update({
                # Physical items that can't be delivered: collected in clinic.
                "collect": [f"{i['qty']} x {i['name']}" for i in items
                            if is_physical(i["key"] or "") and i["key"] not in DELIVERABLE_KEYS],
                "recipient_is_buyer": to_buyer,
                "recipient_name": name if to_buyer else meta.get("recipient_name", ""),
                "recipient_phone": phone if to_buyer else meta.get("recipient_phone", ""),
                "street": meta.get("address_street", ""),
                "unit": meta.get("address_unit", ""),
                "postal": meta.get("address_postal", ""),
                "instructions": meta.get("delivery_instructions", ""),
            })
    return {
        "session_id": sess["id"],
        "livemode": bool(sess.get("livemode")),
        "paid": sess.get("payment_status") == "paid",
        "payment_intent": pi.get("id"),
        "plato_invoice_id": (pi.get("metadata") or {}).get("plato_invoice_id"),
        "total": (sess.get("amount_total") or 0) / 100,
        "notified": (pi.get("metadata") or {}).get("goji_notified") == "1",
        "customer_notified": (pi.get("metadata") or {}).get("goji_customer_notified") == "1",
        "name": name,
        "email": (cust.get("email") or "").strip().lower(),
        "phone": phone,
        "attendee": fields.get("attendee") or fields.get("recipient") or "",
        "order_type": otype,
        "fulfilment": fulfilment,
        "gift_message": meta.get("gift_message", ""),
        "items": items,
    }


def fulfilment_lines(order: dict) -> list[str]:
    """Human-readable fulfilment details, for the Plato notes and the team email."""
    f = order.get("fulfilment")
    out = []
    if f and f["method"] == "pickup":
        out.append("PICK UP at Goji, Lentor Modern")
    elif f:
        addr = ", ".join(x for x in (f.get("street"), f.get("unit") and f"#{f['unit'].lstrip('#')}",
                                     f.get("postal") and f"Singapore {f['postal']}") if x)
        who = "the buyer" if f.get("recipient_is_buyer") else "recipient"
        what = "GIFT BOX" if f.get("collect") else ""
        out.append(f"DELIVER {what + ' ' if what else ''}TO {f.get('recipient_name')} ({who}, "
                   f"{f.get('recipient_phone')}): {addr}")
        if f.get("instructions"):
            out.append(f"Delivery instructions: {f['instructions']}")
        if f.get("collect"):
            out.append(f"PICK UP at Goji, Lentor Modern: {', '.join(f['collect'])}")
    if order.get("gift_message"):
        out.append(f"Gift message: {order['gift_message']}")
    return out


def invoice_payload(order: dict, patient_id: str) -> tuple[dict, list[dict], dict]:
    """(POST /invoice body, items_others list, payment). Mapped items go on the
    invoice; the rest are "other" lines at the paid price. The payment is added
    after every line is on, so it never exceeds the invoice total."""
    mapped = [{"given_id": i["plato_item"], "qty": i["qty"],
               "selling_price": round(i["amount"] / i["qty"], 2)}
              for i in order["items"] if i["plato_item"]]
    others = [{"given_id": f"SHOP-{(i['key'] or 'ITEM').upper()}"[:40], "name": i["name"],
               "qty": i["qty"], "category": "Others",
               "selling_price": round(i["amount"] / i["qty"], 2)}
              for i in order["items"] if not i["plato_item"]]
    tag = "" if order["livemode"] else " (Stripe TEST mode)"
    notes = f"Website shop order {order['session_id']}{tag}"
    if order["attendee"]:
        notes += f". Attending/recipient: {order['attendee']}"
    notes += "".join(f". {line}" for line in fulfilment_lines(order))
    body = {
        "patient_id": patient_id,
        "date": datetime.now(SGT).strftime("%Y-%m-%d"),
        "invoice_notes": "Paid online (gojiphysio.com/shop)",
        "notes": notes,
        "location": os.environ.get("SHOP_PLATO_LOCATION", "SG"),
        "items": mapped,
    }
    payment = {"mode": PAYMENT_MODE, "amount": order["total"],
               "ref": order["payment_intent"] or order["session_id"]}
    if os.environ.get("SHOP_PLATO_DOCTOR"):
        body["doctor"] = os.environ["SHOP_PLATO_DOCTOR"]
    return body, others, payment


# --- Plato ------------------------------------------------------------------

def _rows(resp) -> list[dict]:
    if isinstance(resp, list):
        return resp
    if isinstance(resp, dict):
        data = resp.get("data", resp.get("results"))
        if isinstance(data, list):
            return data
        if resp.get("_id"):
            return [resp]
    return []


def _search(plato, params: dict) -> list[dict]:
    try:
        return _rows(plato.get("search/patient", params))
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return []  # some Plato search endpoints answer "no match" with 404
        raise


def find_patient(plato, order: dict) -> tuple[str | None, str]:
    """(patient_id, how). Test-mode orders always resolve to the test patient."""
    if not order["livemode"]:
        rows = _search(plato, {"query": TEST_PATIENT})
        hit = next((r for r in rows if (r.get("name") or "").strip() == TEST_PATIENT), None)
        return (hit["_id"], "test patient") if hit else (None, "test patient (create)")
    if order["phone"]:
        rows = _search(plato, {"telephone": order["phone"]})
        if len(rows) > 1 and order["email"]:
            rows = [r for r in rows if (r.get("email") or "").strip().lower() == order["email"]] or rows
        if rows:
            return rows[0]["_id"], "phone" + (" (several matches: check)" if len(rows) > 1 else "")
    if order["email"]:
        rows = _search(plato, {"email": order["email"]})
        if rows:
            return rows[0]["_id"], "email"
    return None, "new patient"


def new_patient_body(order: dict) -> dict:
    if not order["livemode"]:
        return {"name": TEST_PATIENT, "notes": "Test patient for website shop checkouts. Not a real person."}
    return {"name": order["name"] or "Website shop customer", "telephone": order["phone"],
            "email": order["email"]}


def _invoice_doctor(plato, invoice_id: str) -> str | None:
    rows = _rows(plato.get("invoice", {"invoice_id": invoice_id, "include_drafts": "true"}))
    return rows[0].get("doctor") if rows else None


def _check_doctor(plato, invoice_id: str, want: str) -> None:
    """Plato swaps an unknown doctor code for a clinician without an error, which
    would credit a shop sale to them. Correct it, or stop before taking payment."""
    if _invoice_doctor(plato, invoice_id) == want:
        return
    plato.put("invoice", {"invoice_id": invoice_id, "doctor": want})
    got = _invoice_doctor(plato, invoice_id)
    if got != want:
        raise ShopError(f"Plato filed invoice {invoice_id} under doctor {got!r}, not {want!r}: "
                        f"is {want!r} a doctor code in Plato? Invoice left unpaid and unfinalised.",
                        "plato_doctor")


def is_physical(key: str) -> bool:
    return key.startswith(PHYSICAL_PREFIXES)


def order_type(keys: list[str]) -> str:
    phys = [is_physical(k) for k in keys]
    return "physical" if phys and all(phys) else ("mixed" if any(phys) else "service")


def _sg_phone(raw: str) -> str | None:
    """'+65 9123 4567' / '91234567' -> '91234567'; None if not a Singapore number."""
    d = re.sub(r"[\s()-]", "", raw or "")
    d = d[3:] if d.startswith("+65") else (d[2:] if d.startswith("65") and len(d) == 10 else d)
    return d if re.fullmatch(r"[3689]\d{7}", d) else None


def _text(v, limit: int) -> str:
    """One trimmed line of buyer text, control characters dropped."""
    t = re.sub(r"[\x00-\x1f\x7f]+", " ", str(v or "")).strip()
    return re.sub(r" {2,}", " ", t)[:limit]


def fulfilment_meta(keys: list[str], fulfilment, gift_message) -> dict[str, str]:
    """Validate the site's fulfilment step for this cart; return the Checkout
    Session metadata to store with the order. Raises ShopError(bad_request)."""
    otype = order_type(keys)
    meta = {"order_type": otype}
    if otype != "service":
        f = fulfilment if isinstance(fulfilment, dict) else {}
        method = f.get("method")
        if method not in ("pickup", "delivery"):
            raise ShopError("choose pick up or delivery", "bad_request")
        if method == "delivery" and not DELIVERABLE_KEYS.intersection(keys):
            raise ShopError("delivery is only available for the gift box", "bad_request")
        meta["fulfilment"] = method
        if method == "delivery":
            to_buyer = bool(f.get("recipient_is_buyer"))
            street, unit = _text(f.get("street"), 200), _text(f.get("unit"), 20)
            postal = re.sub(r"\s", "", str(f.get("postal") or ""))
            if not street:
                raise ShopError("street address required", "bad_request")
            if not re.fullmatch(r"\d{6}", postal):
                raise ShopError("postal code must be 6 digits", "bad_request")
            meta.update({"recipient_is_buyer": "1" if to_buyer else "0",
                         "address_street": street, "address_postal": postal})
            if unit:
                meta["address_unit"] = unit
            if not to_buyer:
                name, phone = _text(f.get("recipient_name"), 100), _sg_phone(str(f.get("recipient_phone") or ""))
                if not name:
                    raise ShopError("recipient name required", "bad_request")
                if not phone:
                    raise ShopError("recipient mobile must be a Singapore number", "bad_request")
                meta.update({"recipient_name": name, "recipient_phone": phone})
            instructions = _text(f.get("instructions"), 300)
            if instructions:
                meta["delivery_instructions"] = instructions
    gift = _text(gift_message, MAX_GIFT_MESSAGE) if any(k in GIFT_KEYS for k in keys) else ""
    if gift:
        meta["gift_message"] = gift
    return meta


def submit_message(otype: str) -> str:
    msg = SUBMIT_MESSAGES[otype]
    if POLICY_URL and not tos_required():  # the tick box says it instead
        msg += f" By paying you agree to our [Shop & Purchase Policy]({POLICY_URL})."
    return msg


def checkout_params(cart: list[dict], prices: dict[str, dict], origin: str,
                    client_ref: str | None = None, fulfilment=None,
                    gift_message=None) -> list[tuple[str, str]]:
    """Stripe Checkout Session form params for a cart of {key, qty[, amount]}.
    Every line is inline price_data: the amount comes from the item's synced
    Stripe Price (or the bounded voucher amount), the name is the product name
    alone (so Checkout shows no SKU description), and the metadata carries the
    goji key and Plato item for invoicing. Delivery adds one flat fee line."""
    if not cart or len(cart) > 20:
        raise ShopError("empty or oversized cart", "bad_request")
    keys = [str(line.get("key") or "") for line in cart]
    meta = fulfilment_meta(keys, fulfilment, gift_message)
    params: list[tuple[str, str]] = [
        ("mode", "payment"),
        ("success_url", f"{origin}/shop/thanks/?session_id={{CHECKOUT_SESSION_ID}}"),
        ("cancel_url", f"{origin}/shop/"),
        ("name_collection[individual][enabled]", "true"),
        ("name_collection[individual][optional]", "false"),
        ("phone_number_collection[enabled]", "true"),
        ("custom_text[submit][message]", submit_message(meta["order_type"])),
        ("payment_intent_data[description]", "Goji website shop"),
    ]
    if tos_required() and POLICY_URL:
        params += [("consent_collection[terms_of_service]", "required"),
                   ("custom_text[terms_of_service_acceptance][message]",
                    f"I agree to Goji's [Shop & Purchase Policy]({POLICY_URL})."),]
    params += [(f"metadata[{k}]", v) for k, v in meta.items()]
    if client_ref and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", client_ref):
        params.append(("client_reference_id", client_ref))
    has_voucher = False
    for n, (key, line) in enumerate(zip(keys, cart)):
        try:
            qty = int(line.get("qty", 1))
        except (TypeError, ValueError):
            qty = 0
        if not 1 <= qty <= MAX_QTY:
            raise ShopError(f"bad quantity for {key}", "bad_request")
        p = prices.get(key)
        if not p:
            raise ShopError(f"unknown item {key}", "bad_request")
        if p["price"]:
            cents = p["amount"]
        else:  # voucher: buyer-chosen amount
            has_voucher = True
            try:
                amount = int(line.get("amount") or 0)
            except (TypeError, ValueError):
                amount = 0
            if not VOUCHER_MIN <= amount <= VOUCHER_MAX:
                raise ShopError("voucher amount out of range", "bad_request")
            cents = amount * 100
        params += _line(n, p.get("name") or key, cents, qty, key, p.get("plato_item"))
    # The purchaser's name, email and mobile are Stripe's own fields; only a
    # voucher asks one more thing.
    if has_voucher:
        params += [("custom_fields[0][key]", "recipient"), ("custom_fields[0][type]", "text"),
                   ("custom_fields[0][label][type]", "custom"),
                   ("custom_fields[0][label][custom]", "Voucher recipient's name"),
                   ("custom_fields[0][optional]", "true")]
    return params


def _line(n: int, name: str, cents: int, qty: int, key: str, plato_item) -> list[tuple[str, str]]:
    pre = f"line_items[{n}]"
    out = [(f"{pre}[price_data][currency]", "sgd"),
           (f"{pre}[price_data][unit_amount]", str(int(cents))),
           (f"{pre}[price_data][product_data][name]", name),
           (f"{pre}[price_data][product_data][metadata][goji_key]", key),
           (f"{pre}[quantity]", str(qty))]
    if plato_item:
        out.append((f"{pre}[price_data][product_data][metadata][plato_item]", plato_item))
    return out


def create_checkout(cart: list[dict], origin: str, client_ref: str | None = None,
                    stripe: StripeClient | None = None, fulfilment=None,
                    gift_message=None) -> str:
    """Returns the Stripe Checkout URL for a cart."""
    stripe = stripe or StripeClient()
    sess = stripe.create_session(checkout_params(cart, stripe.prices(), origin, client_ref,
                                                 fulfilment, gift_message))
    log.info("shop checkout %s: %s", sess.get("id"), [(c.get("key"), c.get("qty")) for c in cart])
    return sess["url"]


def _lock(session_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(session_id, threading.Lock())


def order_ref(session_id: str) -> str:
    """The short order reference the thanks page shows: last 8 of the session id."""
    return session_id[-8:].upper()


def next_steps(order: dict) -> list[str]:
    """What happens next, for the buyer's confirmation email (mirrors the
    thanks page, shop/thanks.astro)."""
    f = order.get("fulfilment") or {}
    collect = ("will be ready for collection at Goji, Lentor Modern within "
               "3–5 working days. We'll let you know when it's ready.")
    if f.get("method") != "delivery":
        goods = f"Your order {collect}"
    elif f.get("collect"):
        goods = ("Your gift box will be delivered within 3–5 working days. Your other "
                 "items will be ready for collection at Goji, Lentor Modern within "
                 "3–5 working days. We'll let you know when they're ready.")
    else:
        goods = "Your order will be delivered within 3–5 working days."
    services = "We'll be in touch within 3–5 working days to arrange your purchase."
    otype = order.get("order_type")
    if otype == "physical":
        return [goods]
    if otype == "mixed":
        return [services.replace("your purchase", "your sessions or vouchers"), goods]
    return [services]


def _notify_once(order: dict, stripe: StripeClient) -> None:
    """Email the team, and the buyer their order confirmation, once per payment
    each: a flag on the PaymentIntent is set only after that email went out
    (caller holds the lock), so a failed send is retried on the next call."""
    if not order["payment_intent"]:
        return
    sends = []
    if not order["notified"]:
        sends.append(("goji_notified", lambda: mailer.send_admin_shop_email(order, fulfilment_lines(order))))
    if not order.get("customer_notified") and order.get("email"):
        sends.append(("goji_customer_notified", lambda: mailer.send_customer_shop_email(
            order, order_ref(order["session_id"]), next_steps(order))))
    for flag, send in sends:
        if send():
            try:
                stripe.tag(order["payment_intent"], {flag: "1"})
            except Exception:
                log.exception("shop %s: emailed (%s) but could not flag the payment",
                              order["session_id"], flag)


def fulfil(session_id: str, plato, stripe: StripeClient | None = None) -> dict:
    """Make sure a paid Checkout Session has its Plato invoice. Safe to call any
    number of times. Returns {status, ...}; status is one of
    already | invoiced | dry_run | unpaid."""
    if not re.fullmatch(r"cs_(test|live)_[A-Za-z0-9]+", session_id or ""):
        raise ShopError("bad session id", "bad_request")
    stripe = stripe or StripeClient()
    with _lock(session_id):
        order = order_from_session(stripe.session(session_id))
        base = {"session_id": session_id, "livemode": order["livemode"], "total": order["total"],
                "items": [i["name"] for i in order["items"]], "order_type": order["order_type"],
                "fulfilment": (order["fulfilment"] or {}).get("method"),
                "collect_too": bool((order["fulfilment"] or {}).get("collect"))}
        if not order["paid"]:
            return {**base, "status": "unpaid"}
        _notify_once(order, stripe)
        if order["plato_invoice_id"]:
            return {**base, "status": "already", "invoice_id": order["plato_invoice_id"]}

        if plato is None:  # sandbox: no Plato at all
            patient_id, how = None, "skipped (sandbox, no Plato)"
        else:
            patient_id, how = find_patient(plato, order)
        plan = {"patient_match": how}
        if dry_run():
            body, others, payment = invoice_payload(order, patient_id or "<new patient>")
            plan.update({"create_patient": None if patient_id else new_patient_body(order),
                         "invoice": body, "items_others": others,
                         "payment": payment, "finalize": True})
            log.info("shop DRY RUN %s: %s", session_id, plan)
            return {**base, "status": "dry_run", "plan": plan}

        if not os.environ.get("SHOP_PLATO_DOCTOR"):
            raise ShopError("SHOP_PLATO_DOCTOR not set (Plato rejects invoices without one)", "config")
        if not patient_id:
            created = plato.post("patient", new_patient_body(order))
            patient_id = created.get("_id") or (created.get("data") or {}).get("_id")
            if not patient_id:
                raise ShopError(f"Plato patient create returned no id: {created}", "plato")
        body, others, payment = invoice_payload(order, patient_id)
        inv = plato.post("invoice", body)
        invoice_id = inv.get("_id") or inv.get("invoice_id") or (inv.get("data") or {}).get("_id")
        if not invoice_id:
            raise ShopError(f"Plato invoice create returned no id: {inv}", "plato")
        _check_doctor(plato, invoice_id, body["doctor"])
        if others:
            plato.post("invoice/items_others", {"invoice_id": invoice_id, "method": "append", "items": others})
        plato.post("invoice/payment", {"invoice_id": invoice_id, **payment})
        plato.post("invoice/finalize", {"invoice_id": invoice_id})
        if order["payment_intent"]:
            stripe.tag_payment(order["payment_intent"], invoice_id)
        log.info("shop invoiced %s -> Plato invoice %s (%s)", session_id, invoice_id, how)
        return {**base, "status": "invoiced", "invoice_id": invoice_id, "patient_match": how}
