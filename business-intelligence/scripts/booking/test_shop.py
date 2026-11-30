"""Unit tests for shop fulfilment (stub Stripe + Plato: no network, no writes)."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from booking import shop


SOCK_LINE = {
    "description": "Goji Girl Socks (Grip)", "quantity": 1, "amount_total": 2000,
    "price": {"lookup_key": "goji_socks-girl-grip_2000",
              "product": {"name": "Goji Girl Socks (Grip)", "metadata": {"goji_key": "socks-girl-grip"}}},
}
BOX_LINE = {
    "description": "The Goji Mama | Postpartum Gift Box", "quantity": 1, "amount_total": 19900,
    "price": {"lookup_key": "goji_gift-box-postpartum_19900",
              "product": {"name": "The Goji Mama | Postpartum Gift Box",
                          "metadata": {"goji_key": "gift-box-postpartum"}}},
}


def session(livemode=False, paid=True, pi_meta=None, plato_item=None, phone="+6591234567"):
    return {
        "id": f"cs_{'live' if livemode else 'test'}_abc123",
        "mode": "payment", "livemode": livemode,
        "payment_status": "paid" if paid else "unpaid",
        "amount_total": 2000,
        "payment_intent": {"id": "pi_123", "metadata": pi_meta or {}},
        "customer_details": {"name": "Jane Tan", "email": "Jane@Example.com", "phone": phone},
        "custom_fields": [],
        "line_items": {"data": [{
            "description": "Goji Girl Socks (Grip)", "quantity": 1, "amount_total": 2000,
            "price": {"lookup_key": "goji_socks-girl-grip_2000",
                      "product": {"name": "Goji Girl Socks (Grip)",
                                  "metadata": {"goji_key": "socks-girl-grip",
                                               **({"plato_item": plato_item} if plato_item else {})}}},
        }]},
    }


class StubStripe:
    def __init__(self, sess):
        self.sess = sess
        self.tagged = []

    def session(self, sid):
        return self.sess

    def tag_payment(self, pi, inv):
        self.tagged.append((pi, inv))
        self.sess["payment_intent"]["metadata"]["plato_invoice_id"] = inv


class StubPlato:
    def __init__(self, patients=None, swap_doctor=None):
        self.patients = patients or {}
        self.searches, self.posts, self.puts = [], [], []
        self.doctor = None
        self.swap_doctor = swap_doctor  # mimic Plato replacing an unknown code

    def get(self, path, params=None):
        if path == "invoice":
            return {"data": [{"doctor": self.doctor}]}
        self.searches.append(params)
        for v in params.values():
            if v in self.patients:
                return {"data": self.patients[v]}
        return {"data": []}

    def post(self, path, payload):
        self.posts.append((path, payload))
        if path == "invoice":
            self.doctor = self.swap_doctor or payload.get("doctor")
        return {"_id": "pat_new" if path == "patient" else "inv_1"}

    def put(self, path, payload):
        self.puts.append((path, payload))
        if not self.swap_doctor:
            self.doctor = payload.get("doctor")
        return {"success": True}


@pytest.fixture
def live_writes(monkeypatch):
    monkeypatch.setenv("SHOP_PLATO_DRY_RUN", "0")
    monkeypatch.setenv("SHOP_PLATO_DOCTOR", "PCL")


def test_dry_run_is_the_default_and_writes_nothing(monkeypatch):
    monkeypatch.delenv("SHOP_PLATO_DRY_RUN", raising=False)
    plato = StubPlato()
    out = shop.fulfil("cs_test_abc123", plato, StubStripe(session()))
    assert out["status"] == "dry_run" and plato.posts == []
    assert out["plan"]["payment"] == {"mode": "Stripe", "amount": 20.0, "ref": "pi_123"}


def test_test_mode_always_bills_the_test_patient(live_writes):
    plato = StubPlato({"ZZ Goji Shop Test": [{"_id": "pat_test", "name": "ZZ Goji Shop Test"}],
                       "91234567": [{"_id": "pat_real", "name": "Jane Tan"}]})
    out = shop.fulfil("cs_test_abc123", plato, StubStripe(session()))
    assert out["status"] == "invoiced"
    inv = dict(plato.posts)["invoice"]
    assert inv["patient_id"] == "pat_test"          # not Jane, even though her phone matches
    assert "TEST mode" in inv["notes"] and inv["location"] == "SG" and inv["doctor"] == "PCL"


def test_live_matches_phone_and_writes_invoice_payment_finalize(live_writes):
    plato = StubPlato({"91234567": [{"_id": "pat_real", "name": "Jane Tan"}]})
    stripe = StubStripe(session(livemode=True))
    out = shop.fulfil("cs_live_abc123", plato, stripe)
    assert [p for p, _ in plato.posts] == ["invoice", "invoice/items_others", "invoice/payment", "invoice/finalize"]
    assert dict(plato.posts)["invoice"]["patient_id"] == "pat_real"
    other = dict(plato.posts)["invoice/items_others"]["items"][0]
    assert other["name"] == "Goji Girl Socks (Grip)" and other["selling_price"] == 20.0
    assert stripe.tagged == [("pi_123", "inv_1")] and out["patient_match"] == "phone"


def test_mapped_item_goes_on_the_invoice(live_writes):
    plato = StubPlato({"91234567": [{"_id": "pat_real"}]})
    shop.fulfil("cs_live_abc123", plato, StubStripe(session(livemode=True, plato_item="SOCK-G")))
    assert dict(plato.posts)["invoice"]["items"] == [{"given_id": "SOCK-G", "qty": 1, "selling_price": 20.0}]
    assert "invoice/items_others" not in dict(plato.posts)


def test_unknown_buyer_gets_a_new_patient(live_writes):
    plato = StubPlato()
    shop.fulfil("cs_live_abc123", plato, StubStripe(session(livemode=True)))
    assert plato.posts[0] == ("patient", {"name": "Jane Tan", "telephone": "91234567",
                                          "email": "jane@example.com"})
    assert dict(plato.posts)["invoice"]["patient_id"] == "pat_new"


def test_second_call_is_a_no_op(live_writes):
    plato = StubPlato({"91234567": [{"_id": "pat_real"}]})
    stripe = StubStripe(session(livemode=True))
    shop.fulfil("cs_live_abc123", plato, stripe)
    n = len(plato.posts)
    again = shop.fulfil("cs_live_abc123", plato, stripe)
    assert again["status"] == "already" and len(plato.posts) == n


def test_unpaid_session_writes_nothing(live_writes):
    plato = StubPlato()
    out = shop.fulfil("cs_test_abc123", plato, StubStripe(session(paid=False)))
    assert out["status"] == "unpaid" and plato.posts == []


def test_bad_session_id_rejected():
    with pytest.raises(shop.ShopError):
        shop.fulfil("not-a-session", StubPlato(), StubStripe(session()))


def test_local_phone():
    assert shop.local_phone("+65 9123 4567") == "91234567"
    assert shop.local_phone("+44 7700 900123") == "447700900123"


def test_webhook_signature():
    payload = json.dumps({"type": "x"}).encode()
    t = 1_800_000_000
    sig = hmac.new(b"whsec_x", f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    assert shop.verify_webhook(payload, f"t={t},v1={sig}", "whsec_x", now=t)
    assert not shop.verify_webhook(payload, f"t={t},v1={sig}", "whsec_other", now=t)
    assert not shop.verify_webhook(payload, f"t={t},v1={sig}", "whsec_x", now=t + 3600)


def test_real_write_needs_a_doctor(live_writes, monkeypatch):
    monkeypatch.delenv("SHOP_PLATO_DOCTOR")
    plato = StubPlato({"91234567": [{"_id": "pat_real"}]})
    with pytest.raises(shop.ShopError) as e:
        shop.fulfil("cs_live_abc123", plato, StubStripe(session(livemode=True)))
    assert e.value.code == "config" and plato.posts == []


def test_swapped_doctor_stops_before_payment(live_writes):
    plato = StubPlato({"91234567": [{"_id": "pat_real"}]}, swap_doctor="PCN")
    with pytest.raises(shop.ShopError) as e:
        shop.fulfil("cs_live_abc123", plato, StubStripe(session(livemode=True)))
    assert e.value.code == "plato_doctor"
    assert [p for p, _ in plato.posts] == ["invoice"]      # no payment, no finalise
    assert plato.puts == [("invoice", {"invoice_id": "inv_1", "doctor": "PCL"})]


PRICES = {
    "socks-girl-grip": {"price": "price_sock", "amount": 2000, "product": "goji_socks_girl_grip", "name": "Socks"},
    "pp-1to1-5": {"price": "price_pp5", "amount": 66900, "product": "goji_pp_1to1_5", "name": "PP"},
    "gift-voucher": {"price": None, "amount": None, "product": "goji_gift_voucher", "name": "Voucher"},
}


def _p(params):
    return dict(params)


PICKUP = {"method": "pickup"}
DELIVERY = {"method": "delivery", "recipient_is_buyer": False, "recipient_name": "Mei Lim",
            "recipient_phone": "+65 8123 4567", "street": "1 Lentor Ave", "unit": "#05-12",
            "postal": "786001", "instructions": "Leave with the guard"}
BOX = {**PRICES, "gift-box-postpartum": {"price": "price_box", "amount": 19900, "product": "p_box",
                                         "name": "The Goji Mama | Postpartum Gift Box", "plato_item": None}}


def test_cart_uses_stripe_prices_not_browser_amounts():
    params = _p(shop.checkout_params(
        [{"key": "socks-girl-grip", "qty": 2, "amount": 1}, {"key": "pp-1to1-5", "qty": 1}],
        PRICES, "https://www.gojiphysio.com", "visitor_1", PICKUP))
    assert params["line_items[0][price_data][unit_amount]"] == "2000" and params["line_items[0][quantity]"] == "2"
    assert params["line_items[0][price_data][product_data][metadata][goji_key]"] == "socks-girl-grip"
    assert params["line_items[1][price_data][unit_amount]"] == "66900"
    assert params["success_url"] == "https://www.gojiphysio.com/shop/thanks/?session_id={CHECKOUT_SESSION_ID}"
    assert params["client_reference_id"] == "visitor_1"


def test_checkout_shows_names_only_and_asks_for_the_buyer_once():
    params = _p(shop.checkout_params([{"key": "pp-1to1-5", "qty": 1}], PRICES, "https://x"))
    assert params["line_items[0][price_data][product_data][name]"] == "PP"
    assert not any("product_data][description]" in k or k.endswith("[price]") for k in params)  # no SKU description
    assert params["name_collection[individual][enabled]"] == "true"
    assert params["phone_number_collection[enabled]"] == "true"
    assert not any(k.startswith("custom_fields") for k in params)          # no separate "Your name"


def test_physical_cart_must_choose_pickup_or_delivery():
    with pytest.raises(shop.ShopError):
        shop.checkout_params([{"key": "socks-girl-grip", "qty": 1}], PRICES, "https://x")
    with pytest.raises(shop.ShopError):
        shop.checkout_params([{"key": "socks-girl-grip", "qty": 1}], PRICES, "https://x", None, {"method": "post"})


def test_pickup_and_gift_box_delivery_never_add_a_fee():
    cart = [{"key": "socks-girl-grip", "qty": 3}, {"key": "gift-box-postpartum", "qty": 1}]
    pick = _p(shop.checkout_params(cart, BOX, "https://x", None, PICKUP))
    assert "line_items[2][quantity]" not in pick and pick["metadata[fulfilment]"] == "pickup"
    assert not any(k.startswith("metadata[address") for k in pick)
    dlv = _p(shop.checkout_params(cart, BOX, "https://x", None, DELIVERY))
    assert "line_items[2][quantity]" not in dlv
    assert not any(v == "delivery" for k, v in dlv.items() if k.endswith("[goji_key]"))
    assert dlv["metadata[recipient_phone]"] == "81234567" and dlv["metadata[address_postal]"] == "786001"


def test_delivery_only_for_the_gift_box():
    for cart in ([{"key": "socks-girl-grip", "qty": 1}],
                 [{"key": "socks-girl-grip", "qty": 1}, {"key": "pp-1to1-5", "qty": 1}]):
        with pytest.raises(shop.ShopError, match="only available for the gift box"):
            shop.checkout_params(cart, BOX, "https://x", None, DELIVERY)


def test_services_and_vouchers_never_get_a_delivery_fee():
    params = _p(shop.checkout_params([{"key": "pp-1to1-5", "qty": 1}, {"key": "gift-voucher", "amount": 100}],
                                     PRICES, "https://x", None, DELIVERY))
    assert "line_items[2][quantity]" not in params and "metadata[fulfilment]" not in params
    assert params["metadata[order_type]"] == "service"


@pytest.mark.parametrize("bad", [{"street": ""}, {"postal": "12345"}, {"recipient_name": ""},
                                 {"recipient_phone": "12345678"}])
def test_delivery_details_validated(bad):
    with pytest.raises(shop.ShopError):
        shop.checkout_params([{"key": "gift-box-postpartum", "qty": 1}], BOX, "https://x", None, {**DELIVERY, **bad})


def test_i_am_the_recipient_skips_recipient_fields():
    f = {"method": "delivery", "recipient_is_buyer": True, "street": "1 Lentor Ave", "postal": "786001"}
    params = _p(shop.checkout_params([{"key": "gift-box-postpartum", "qty": 1}], BOX, "https://x", None, f))
    assert params["metadata[recipient_is_buyer]"] == "1" and "metadata[recipient_name]" not in params


def test_gift_message_only_with_the_gift_box():
    box = _p(shop.checkout_params([{"key": "gift-box-postpartum", "qty": 1}], BOX, "https://x", None, PICKUP,
                                  "Congrats!\nLove, us"))
    assert box["metadata[gift_message]"] == "Congrats! Love, us"
    socks = _p(shop.checkout_params([{"key": "socks-girl-grip", "qty": 1}], PRICES, "https://x", None, PICKUP, "hi"))
    assert "metadata[gift_message]" not in socks


def test_footer_message_by_order_type():
    msg = lambda cart, f=PICKUP: _p(shop.checkout_params(cart, BOX, "https://x", None, f))["custom_text[submit][message]"]
    assert msg([{"key": "socks-girl-grip"}]).startswith("Orders are fulfilled within 3–5 working days")
    assert msg([{"key": "pp-1to1-5"}]).startswith("We'll be in touch via WhatsApp within 3–5 working days to arrange")
    assert "Physical products are fulfilled" in msg([{"key": "pp-1to1-5"}, {"key": "socks-girl-grip"}])
    assert "terms" not in msg([{"key": "pp-1to1-5"}]).lower()


def _paid_delivery_session(to_buyer=False, socks_too=False):
    s = session()
    s["line_items"]["data"] = [BOX_LINE] + ([SOCK_LINE] if socks_too else [])
    s["metadata"] = {"order_type": "physical", "fulfilment": "delivery", "address_street": "1 Lentor Ave",
                     "address_unit": "05-12", "address_postal": "786001", "gift_message": "Congrats",
                     "recipient_is_buyer": "1" if to_buyer else "0",
                     **({} if to_buyer else {"recipient_name": "Mei Lim", "recipient_phone": "81234567"})}
    s["collected_information"] = {"individual_name": "Jane Tan"}
    return s


def test_order_carries_fulfilment_and_buyer_as_recipient():
    order = shop.order_from_session(_paid_delivery_session(to_buyer=True))
    f = order["fulfilment"]
    assert f["method"] == "delivery" and f["recipient_name"] == "Jane Tan" and f["recipient_phone"] == "91234567"
    lines = shop.fulfilment_lines(order)
    assert lines[0] == "DELIVER TO Jane Tan (the buyer, 91234567): 1 Lentor Ave, #05-12, Singapore 786001"
    assert "Gift message: Congrats" in lines
    assert len(shop.next_steps(order)) == 1 and "delivered" in shop.next_steps(order)[0]


def test_mixed_delivery_order_collects_the_socks():
    order = shop.order_from_session(_paid_delivery_session(to_buyer=True, socks_too=True))
    assert order["fulfilment"]["collect"] == ["1 x Goji Girl Socks (Grip)"]
    lines = shop.fulfilment_lines(order)
    assert lines[0].startswith("DELIVER GIFT BOX TO Jane Tan")
    assert "PICK UP at Goji, Lentor Modern: 1 x Goji Girl Socks (Grip)" in lines
    steps = shop.next_steps(order)[0]
    assert "gift box will be delivered" in steps and "other items will be ready for collection" in steps


def test_payment_link_order_defaults_to_pickup():
    order = shop.order_from_session(session())
    assert order["order_type"] == "physical" and order["fulfilment"] == {"method": "pickup"}


def test_fulfilment_goes_on_invoice_notes():
    order = shop.order_from_session(_paid_delivery_session())
    body, _, _ = shop.invoice_payload(order, "pat_1")
    assert "DELIVER TO Mei Lim (recipient, 81234567)" in body["notes"] and "Gift message: Congrats" in body["notes"]


class NotifyStripe(StubStripe):
    def tag(self, pi, meta):
        self.sess["payment_intent"]["metadata"].update(meta)


def test_team_is_notified_once(monkeypatch):
    sent = []
    monkeypatch.setattr(shop.mailer, "send_admin_shop_email", lambda o, lines: sent.append(lines) or True)
    stripe = NotifyStripe(_paid_delivery_session())
    shop.fulfil("cs_test_abc123", None, stripe)
    out = shop.fulfil("cs_test_abc123", None, stripe)
    assert len(sent) == 1 and out["fulfilment"] == "delivery" and out["order_type"] == "physical"


def test_unpaid_order_notifies_nobody(monkeypatch):
    sent = []
    monkeypatch.setattr(shop.mailer, "send_admin_shop_email", lambda o, lines: sent.append(1) or True)
    s = _paid_delivery_session(); s["payment_status"] = "unpaid"
    shop.fulfil("cs_test_abc123", None, NotifyStripe(s))
    assert sent == []


def test_failed_email_is_retried_next_time(monkeypatch):
    calls = []
    monkeypatch.setattr(shop.mailer, "send_admin_shop_email", lambda o, lines: calls.append(1) or len(calls) > 1)
    stripe = NotifyStripe(_paid_delivery_session())
    shop.fulfil("cs_test_abc123", None, stripe)
    shop.fulfil("cs_test_abc123", None, stripe)
    shop.fulfil("cs_test_abc123", None, stripe)
    assert len(calls) == 2


def test_cart_voucher_amount_bounded():
    params = _p(shop.checkout_params([{"key": "gift-voucher", "qty": 1, "amount": 150}], PRICES, "https://x"))
    assert params["line_items[0][price_data][unit_amount]"] == "15000"
    assert params["custom_fields[0][key]"] == "recipient"
    for bad in (10, 5000):
        with pytest.raises(shop.ShopError):
            shop.checkout_params([{"key": "gift-voucher", "amount": bad}], PRICES, "https://x")


@pytest.mark.parametrize("cart", [[], [{"key": "nope"}], [{"key": "pp-1to1-5", "qty": 11}],
                                  [{"key": "pp-1to1-5", "qty": 0}]])
def test_cart_rejects_bad_input(cart):
    with pytest.raises(shop.ShopError):
        shop.checkout_params(cart, PRICES, "https://x")


def test_merch_only_cart_asks_nothing_extra():
    params = _p(shop.checkout_params([{"key": "socks-girl-grip", "qty": 1}], PRICES, "https://x", None, PICKUP))
    assert not any(k.startswith("custom_fields") for k in params)


def test_sandbox_never_writes_or_reads_plato(monkeypatch):
    monkeypatch.setenv("SHOP_SANDBOX", "1")
    monkeypatch.setenv("SHOP_PLATO_DRY_RUN", "0")       # sandbox overrides it
    out = shop.fulfil("cs_test_abc123", None, StubStripe(session()))
    assert out["status"] == "dry_run" and "sandbox" in out["plan"]["patient_match"]


def test_sandbox_refuses_live_key(monkeypatch):
    monkeypatch.setenv("SHOP_SANDBOX", "1")
    with pytest.raises(shop.ShopError):
        shop.StripeClient(key="sk_live_123")
    shop.StripeClient(key="sk_test_123")


def test_policy_link_in_footer_or_terms_tick_box(monkeypatch):
    cart = [{"key": "pp-1to1-5", "qty": 1}]
    params = dict(shop.checkout_params(cart, PRICES, "https://x"))
    assert "/policies/#shop" in params["custom_text[submit][message]"]
    assert "consent_collection[terms_of_service]" not in params
    monkeypatch.setenv("SHOP_STRIPE_TOS", "1")
    params = dict(shop.checkout_params(cart, PRICES, "https://x"))
    assert params["consent_collection[terms_of_service]"] == "required"
    assert "/policies/#shop" in params["custom_text[terms_of_service_acceptance][message]"]
    assert "By paying" not in params["custom_text[submit][message]"]


def test_buyer_gets_confirmation_once(monkeypatch):
    sent = []
    monkeypatch.setattr(shop.mailer, "send_admin_shop_email", lambda o, lines: True)
    monkeypatch.setattr(shop.mailer, "send_customer_shop_email",
                        lambda o, ref, steps: sent.append((ref, steps)) or True)
    stripe = NotifyStripe(_paid_delivery_session())
    shop.fulfil("cs_test_abc123", None, stripe)
    shop.fulfil("cs_test_abc123", None, stripe)
    assert len(sent) == 1
    ref, steps = sent[0]
    assert ref == shop.order_ref("cs_test_abc123") and "delivered" in steps[0]
    assert stripe.sess["payment_intent"]["metadata"]["goji_customer_notified"] == "1"


def test_buyer_email_retried_independently_of_team(monkeypatch):
    team, buyer = [], []
    monkeypatch.setattr(shop.mailer, "send_admin_shop_email", lambda o, lines: team.append(1) or True)
    monkeypatch.setattr(shop.mailer, "send_customer_shop_email",
                        lambda o, ref, steps: buyer.append(1) or len(buyer) > 1)
    stripe = NotifyStripe(_paid_delivery_session())
    shop.fulfil("cs_test_abc123", None, stripe)
    shop.fulfil("cs_test_abc123", None, stripe)
    shop.fulfil("cs_test_abc123", None, stripe)
    assert len(team) == 1 and len(buyer) == 2


def test_next_steps_promise_no_whatsapp():
    pickup = {"order_type": "physical", "fulfilment": {"method": "pickup"}}
    mixed = {"order_type": "mixed", "fulfilment": {"method": "delivery"}}
    service = {"order_type": "service", "fulfilment": None}
    for o in (pickup, mixed, service):
        assert not any("WhatsApp" in s for s in shop.next_steps(o))
    assert "collection" in shop.next_steps(pickup)[0]
    assert len(shop.next_steps(mixed)) == 2


def test_customer_shop_email_renders(monkeypatch):
    sent = []
    monkeypatch.setattr(shop.mailer, "SMTP_PASS", "x")
    monkeypatch.setattr(shop.mailer, "_send", lambda msg, what, ref: sent.append(msg))
    order = shop.order_from_session(_paid_delivery_session())
    assert shop.mailer.send_customer_shop_email(order, "ABC12345", shop.next_steps(order))
    msg = sent[0]
    body = msg.get_body(("plain",)).get_content()
    assert msg["To"] == order["email"] and "ABC12345" in msg["Subject"]
    assert "Deliver to" in body and "Mei Lim" in body and "Total paid" in body
