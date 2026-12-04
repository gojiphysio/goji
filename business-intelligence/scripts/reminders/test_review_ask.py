"""review_ask.py: the post-visit thank-you with the Google review button.
Pure logic and transport with fakes; no network, no BigQuery."""
from datetime import date

import pytest

import review_ask as ra
import reminder_whatsapp as wa
from test_reminders import FakeResponse, FakeSession

D = date(2026, 12, 3)


def row(pid="p1", phone="9123 4567", name="Sarah Tan", age_band="30-39"):
    return {"patient_id": pid, "appointment_id": f"a-{pid}", "visit_date": D,
            "name": name, "phone": phone, "age_band": age_band}


def go(rows, *, dry_run=False, test_mode=False, skip=(), ok=True, reason="",
       check_raises=False, send_raises=False):
    calls = {"check": [], "send": [], "tell": []}

    def check(to):
        calls["check"].append(to)
        if check_raises:
            raise RuntimeError("down")
        return ok, reason

    def send(to, greeting, ref):
        calls["send"].append((to, greeting))
        if send_raises:
            raise wa.WhatsAppSendError("HTTP 400")
        return f"wamid.{ref}"

    def tell(to, text, wamid):
        calls["tell"].append((to, wamid))

    out = ra.dispatch(rows, dry_run=dry_run, test_mode=test_mode, skip_phones=set(skip),
                      check=check, send=send, tell=tell)
    return out, calls


def statuses(out):
    return [e["status"] for e in out["ledger"]]


def test_sends_with_the_first_name_and_tells_the_assistant():
    out, calls = go([row()])
    assert calls["send"] == [("6591234567", "Sarah")]
    assert calls["tell"] == [("6591234567", "wamid.p1")]
    assert statuses(out) == ["sent"]
    assert out["ledger"][0]["wa_message_id"] == "wamid.p1"


def test_a_child_is_greeted_as_there():
    # The phone on a child's profile is the parent's.
    _, calls = go([row(name="Ethan Lim", age_band="Under 18")])
    assert calls["send"][0][1] == "there"


def test_no_whatsapp_number_is_settled_for_the_visit():
    out, calls = go([row(phone="6123 4567")])  # landline
    assert statuses(out) == ["skipped_no_whatsapp"] and not calls["check"]
    assert "skipped_no_whatsapp" in ra.DONE_FOR_VISIT


def test_someone_reminded_this_run_waits_for_tomorrow():
    out, calls = go([row()], skip={"6591234567"})
    assert statuses(out) == ["skipped_reminder"] and not calls["send"]
    assert "skipped_reminder" not in ra.DONE_FOR_VISIT


def test_one_message_per_number():
    # Two patients on one parent's phone (siblings): one thank-you.
    out, calls = go([row("p1"), row("p2")])
    assert len(calls["send"]) == 1
    assert statuses(out) == ["sent", "skipped_reminder"]


def test_a_chat_with_a_person_is_left_alone_for_this_visit():
    out, calls = go([row()], ok=False, reason="staff_paused")
    assert statuses(out) == ["skipped_chat"] and not calls["send"]
    assert out["ledger"][0]["note"] == "staff_paused"
    assert "skipped_chat" in ra.DONE_FOR_VISIT


@pytest.mark.parametrize("reason", ["kill_switch", "not_live"])
def test_the_assistant_switched_off_retries_tomorrow(reason):
    out, calls = go([row()], ok=False, reason=reason)
    assert statuses(out) == ["skipped_off"] and not calls["send"]
    assert "skipped_off" not in ra.DONE_FOR_VISIT


def test_no_answer_from_the_assistant_means_no_send():
    out, calls = go([row()], check_raises=True)
    assert statuses(out) == ["skipped_no_check"] and not calls["send"]


def test_dry_run_sends_nothing_and_previews():
    out, calls = go([row()], dry_run=True)
    assert not calls["send"] and not calls["tell"]
    assert statuses(out) == ["dry_run"]
    assert out["preview"].startswith("Hi Sarah, thanks for coming in")


def test_a_failed_send_is_retried():
    out, calls = go([row()], send_raises=True)
    assert statuses(out) == ["failed"] and not calls["tell"]


def test_test_mode_ledgers_test():
    out, _ = go([row()], test_mode=True)
    assert statuses(out) == ["test"]


def test_payload_names_the_template_and_has_no_button_params():
    p = ra.build_payload("6591234567", "Sarah")
    assert p["template"]["name"] == "goji_visit_thanks_review"
    assert p["template"]["components"] == [
        {"type": "body", "parameters": [{"type": "text", "text": "Sarah"}]}]


def test_send_goes_through_the_shared_transport(monkeypatch):
    monkeypatch.setattr(wa, "WA_PHONE_NUMBER_ID", "123")
    monkeypatch.setattr(wa, "WA_TOKEN", "tok")
    s = FakeSession()
    assert ra.send("6591234567", "Sarah", "p1", session=s) == "wamid.1"
    assert s.calls[0]["json"]["template"]["name"] == "goji_visit_thanks_review"


def test_test_mode_number_wins_at_the_point_of_send(monkeypatch):
    monkeypatch.setattr(wa, "OVERRIDE_TO", "6599990000")
    s = FakeSession()
    ra.send("6591234567", "Sarah", "p1", session=s)
    assert s.calls[0]["json"]["to"] == "6599990000"


def test_check_asks_the_assistant(monkeypatch):
    monkeypatch.setattr(wa, "WA_AGENT_URL", "https://agent")
    monkeypatch.setattr(wa, "INTERNAL_TOKEN", "t")
    s = FakeSession(FakeResponse(200, {"ok": False, "reason": "human"}))
    assert ra.check("6591234567", session=s) == (False, "human")
    assert s.calls[0]["url"] == "https://agent/internal/review-ask"
    assert s.calls[0]["json"] == {"phone": "6591234567", "phase": "check"}


def test_check_without_the_assistant_configured_raises(monkeypatch):
    monkeypatch.setattr(wa, "WA_AGENT_URL", "")
    with pytest.raises(RuntimeError):
        ra.check("6591234567")


def test_mode_defaults_to_off(monkeypatch):
    monkeypatch.delenv("REVIEW_ASK_MODE", raising=False)
    assert ra.mode() == "off"
    monkeypatch.setenv("REVIEW_ASK_MODE", "LIVE")
    assert ra.mode() == "live"
    monkeypatch.setenv("REVIEW_ASK_MODE", "yes please")
    assert ra.mode() == "off"


def test_off_does_nothing(monkeypatch):
    monkeypatch.setenv("REVIEW_ASK_MODE", "off")
    assert ra.run(object(), "p", "d", job_dry_run=False, skip_phones=set(),
                  test_email_only=False) is None


def test_run_never_raises(monkeypatch):
    monkeypatch.setenv("REVIEW_ASK_MODE", "live")

    class BoomBQ:
        def query(self, *a, **k):
            raise RuntimeError("bq down")

    out = ra.run(BoomBQ(), "p", "d", job_dry_run=False, skip_phones=set(),
                 test_email_only=False)
    assert out["error"] and "failed" in ra.digest_notice(out, "live", False)


def test_digest_notice_lists_names():
    out = {"sent": [{"name": "Sarah Tan", "visit_date": "2026-12-03"}], "preview": "Hi Sarah"}
    assert ra.digest_notice(out, "live", False) == "Google review asks sent to: Sarah Tan."
    assert "dry run" in ra.digest_notice(out, "dry_run", False)
    assert "Hi Sarah" in ra.digest_notice(out, "dry_run", False)


def test_sql_only_suppresses_forever_on_sent_or_test():
    sql = ra.RECIPIENTS_SQL
    assert "e.status IN ('sent', 'test')" in sql
    assert "invoice_items" in sql  # attended = invoiced that day
