"""Booking-source separation and revenue-per-patient denominators."""
import importlib
import os
from datetime import date

import pytest

os.environ.setdefault("DASHBOARD_USER", "founder")
os.environ.setdefault("DASHBOARD_PASS", "founder-pw")
os.environ.setdefault("STAFF_USER", "frontdesk")
os.environ.setdefault("STAFF_PASS", "staff-pw")
app = importlib.import_module("app")
START, END = date(2026, 11, 1), date(2026, 11, 30)


def test_website_funnel_excludes_whatsapp_stages_and_errors(monkeypatch):
    queries = []
    def query(sql):
        queries.append(sql)
        return [
            {"stage": "page_view", "sessions": 10, "is_whatsapp": False},
            {"stage": "confirmed", "sessions": 3, "is_whatsapp": False},
            {"stage": "confirmed", "sessions": 5, "is_whatsapp": True},
            {"stage": "book_error", "detail": "whatsapp_slot_taken", "sessions": 2, "is_whatsapp": True},
            {"stage": "book_error", "detail": "slot_taken", "sessions": 1, "is_whatsapp": False},
        ]
    monkeypatch.setattr(app, "_query", query)
    result = app.fetch_booking_funnel(START, END)
    assert result["booked"] == 3
    assert result["booked_whatsapp"] == 5
    assert result["conversion_pct"] == 30
    assert result["stuck"]["book_error_by_code"] == {"slot_taken": 1}
    assert next(r["sessions"] for r in result["stages"] if r["stage"] == "confirmed") == 3
    assert "COUNT(DISTINCT session_id)" in queries[0]
    assert "DATE(occurred_at, 'Asia/Singapore')" in queries[0]


def test_whatsapp_bookings_need_no_taps_and_do_not_add_lead_wins():
    result = app._build_funnel_paths({}, {}, {"whatsapp": 99}, {},
                                     {"booked": 3, "booked_whatsapp": 5})
    assert result["booked_wa"] == 5
    assert result["wa_taps"] == 0
    assert sum(r["flow"] for r in result["flows"] if r["to"] == "Booked") == 8


def test_website_link_bookings_stay_native():
    result = app._build_funnel_paths({"book_by_slug": {"wa-book": 2}}, {}, {}, {},
                                     {"booked": 2, "booked_whatsapp": 0})
    assert result["booked_native"] == 2
    assert result["booked_wa"] == 0


def test_revenue_per_patient_lifetime_is_not_monthly_average(monkeypatch):
    queries = []
    def query(sql):
        queries.append(sql)
        return [
            {"month": None, "revenue": 1200, "patients": 3},
            {"month": date(2026, 9, 1), "revenue": 300, "patients": 2},
            {"month": date(2026, 11, 1), "revenue": 900, "patients": 3},
        ]
    monkeypatch.setattr(app, "_query", query)
    result = app.fetch_revenue_per_patient(date(2026, 12, 1))
    assert result["all_time"]["average"] == 400
    assert [r["average"] for r in result["months"]] == [150, None, 300, None]
    assert result["months"][-1]["partial"] is True
    assert result["months"][-2]["partial"] is False
    assert "COUNT(DISTINCT patient_id)" in queries[0]
    assert "patient_id IS NOT NULL" in queries[0]
    assert "GROUPING SETS" in queries[0]


@pytest.mark.parametrize("reader,args,key", [
    ("fetch_booking_funnel", (START, END), "booked_whatsapp"),
    ("fetch_revenue_per_patient", (END,), "all_time"),
])
def test_missing_tables_degrade(monkeypatch, reader, args, key):
    def missing(sql):
        raise RuntimeError("missing table")
    monkeypatch.setattr(app, "_query", missing)
    result = getattr(app, reader)(*args)
    assert result[key] == (0 if key == "booked_whatsapp" else {"revenue": 0.0, "patients": 0, "average": None})
