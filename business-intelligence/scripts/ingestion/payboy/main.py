"""Read-only Payboy web export -> sanitised, atomic BigQuery snapshots.

No browser profile, payroll payload, source XLSX, credential or cookie is persisted.
Exit codes: 1 configuration, 2 warehouse/archive, 3 source or validation failure.
"""
from __future__ import annotations

import calendar
import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import sys
import time
import uuid
from datetime import date, datetime, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import openpyxl
import requests
from bs4 import BeautifulSoup

log = logging.getLogger("payboy-ingest")
BASE = "https://payboy.biz"
TEMPLATE = "Goji BI - leave availability"
TEMPLATE_COLUMNS = {1, 11, 15, 16, 19, 20}
EMPLOYEES = {"380885": "PCL", "380888": "PCN", "380887": "PKN", "395497": "ICT"}
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
LEAVE_HEADERS = ("Employee Name", "Approval State", "Start Date", "End Date", "Amount Used", "Days Within Range")
DOWNLOAD_HOST = "payboy-images.s3.ap-southeast-1.amazonaws.com"


class SourceError(Exception):
    """Only fixed, non-sensitive messages belong in this exception."""


def env(name, default=None):
    value = os.environ.get(name, default)
    if not value:
        raise ValueError(f"Missing configuration: {name}")
    return value


def embedded_data(html):
    """Parse Rails gon JSON without evaluating any JavaScript."""
    result = {}
    for script in BeautifulSoup(html, "html.parser").find_all("script"):
        text = script.string or ""
        for match in re.finditer(r"gon\.(\w+)\s*=\s*", text):
            try:
                result[match[1]] = json.JSONDecoder().raw_decode(text[match.end():])[0]
            except ValueError:
                continue
    return result


def parse_leave_date(value, fallback=None):
    if value is None or str(value).strip() in ("", "-"):
        if fallback:
            return fallback, "full"
        raise SourceError("Leave date missing")
    if isinstance(value, datetime):
        return value.date().isoformat(), "full"
    text = str(value).strip()
    match = re.fullmatch(r"(\d{1,2}-[A-Za-z]{3}-\d{4})(?:\s*\(Half Day, (AM|PM)\))?", text)
    if not match:
        raise SourceError("Unsupported leave date format; nothing loaded")
    try:
        day = datetime.strptime(match[1], "%d-%b-%Y").date().isoformat()
    except ValueError as exc:
        raise SourceError("Invalid leave date") from exc
    return day, (match[2] or "full").lower()


def extract_leaves(content, names, start, end):
    """Reject schema drift/unknown staff; drop personal columns before retaining rows."""
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise SourceError("Leave export is not a valid workbook") from exc
    result, found, period_verified = [], False, False
    for sheet in workbook:
        header = None
        for cells in sheet.values:
            if header is None:
                labels = [str(x).strip() if x is not None else "" for x in cells]
                if labels and labels[0] == "Period":
                    parts = labels[1].split(" to ") if len(labels) > 1 else []
                    if len(parts) != 2 or (parse_leave_date(parts[0])[0], parse_leave_date(parts[1])[0]) != (start, end):
                        raise SourceError("Export period does not match requested coverage")
                    period_verified = True
                if all(h in labels for h in LEAVE_HEADERS):
                    header = {h: labels.index(h) for h in LEAVE_HEADERS}
                    found = True
                continue
            get = lambda key: cells[header[key]] if header[key] < len(cells) else None
            name = get("Employee Name")
            if name is None or not str(name).strip():
                continue
            if name not in names:
                raise SourceError("Unexpected employee in restricted export")
            status = str(get("Approval State")).strip().lower()
            if status != "approved":
                raise SourceError("Export did not respect approved-leave filter")
            begin, part = parse_leave_date(get("Start Date"))
            finish, end_part = parse_leave_date(get("End Date"), begin)
            try:
                amount = float(get("Amount Used"))
                within = float(get("Days Within Range"))
            except (ValueError, TypeError) as exc:
                raise SourceError("Invalid leave amount") from exc
            if not math.isfinite(amount) or not math.isfinite(within) or amount < 0 or within < 0 or begin > finish or begin > end or finish < start:
                raise SourceError("Leave dates or amounts outside requested coverage")
            if part != "full" and (begin != finish or amount not in (0, 0.5)):
                raise SourceError("Ambiguous half-day leave")
            if end_part != "full":
                raise SourceError("Multi-date half-day leave needs explicit handling")
            result.append({"clinician_id": names[name], "start_date": begin, "end_date": finish,
                           "day_part": part, "amount_days": amount, "reported_days_within_range": within,
                           "approval_state": status})
    workbook.close()
    if not period_verified:
        raise SourceError("Export period metadata missing")
    if not found:
        raise SourceError("Required leave report headers missing")
    # Identical rows may represent a source duplication. Never silently double-count.
    keys = [json.dumps(row, sort_keys=True) for row in result]
    if len(keys) != len(set(keys)):
        raise SourceError("Duplicate leave applications in export")
    return result


def clean_week(week):
    if week is None:
        return None
    required = [f"{day}_is_workday" for day in DAYS]
    if any(k not in week for k in required):
        raise SourceError("Work-pattern fields missing")
    fields = ["flexible_timing", "default_working_hours"]
    fields += [f"{day}_{suffix}" for day in DAYS for suffix in
               ("start_time", "end_time", "is_workday", "is_half_day", "is_off_day", "working_hours", "ends_next_day", "next_day_time")]
    return {key: week.get(key) for key in fields}


def extract_patterns(employee, clinician):
    if not isinstance(employee.get("employment_periods"), list):
        raise SourceError("Employee work-pattern response changed")
    result = []
    for period in employee["employment_periods"]:
        for scheme in period.get("pay_schemes", []):
            required = ("id", "start_date", "schedule_based", "alternating_weeks", "work_timing")
            if any(k not in scheme or scheme[k] is None for k in required):
                raise SourceError("Incomplete employee work pattern")
            result.append({
                "clinician_id": clinician, "source_id": str(scheme["id"]),
                "effective_start": scheme["start_date"], "effective_end": scheme.get("end_date"),
                "hire_date": period.get("hire_date"), "termination_date": period.get("effective_termination_date"),
                "schedule_based": scheme["schedule_based"], "alternating_weeks": scheme["alternating_weeks"],
                "rotation_anchor_date": scheme.get("rotation_anchor_date"),
                "break_type": scheme.get("break_type"), "break_duration_minutes": scheme.get("break_duration"),
                "break_start": scheme.get("break_start"), "break_end": scheme.get("break_end"),
                "week_a": clean_week(scheme["work_timing"]), "week_b": clean_week(scheme.get("week_b_work_timing")),
                # Payroll patterns have not been reconciled to Plato's clinical roster.
                "clinical_capacity_verified": False,
            })
    if not result:
        raise SourceError("No work pattern for a configured clinician")
    return result


def download_links(html):
    links = []
    for a in BeautifulSoup(html, "html.parser").select("#nav-download-dropdown a[href]"):
        href, text = a["href"], a.get_text(" ", strip=True)
        parsed = urlparse(href)
        if parsed.scheme == "https" and parsed.hostname == DOWNLOAD_HOST and parsed.path.endswith(".xlsx"):
            links.append((href, text))
    return links


class Payboy:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers["Accept"] = "text/html"

    def request(self, method, path, **kwargs):
        if not path.startswith("/") or path.startswith("//"):
            raise SourceError("Invalid Payboy path")
        try:
            response = self.session.request(method, BASE + path, timeout=60, allow_redirects=False, **kwargs)
            # Never forward a credential-bearing POST or session to another origin.
            for _ in range(5):
                if response.status_code not in (301, 302, 303):
                    break
                location = response.headers.get("Location", "")
                if location.startswith("/") and not location.startswith("//"):
                    location = BASE + location
                if urlparse(location).scheme != "https" or urlparse(location).netloc != "payboy.biz":
                    raise SourceError("Unexpected sign-in redirect")
                response = self.session.get(location, timeout=60, allow_redirects=False)
        except requests.RequestException as exc:
            raise SourceError("Payboy network request failed") from exc
        if response.status_code != 200:
            raise SourceError(f"Payboy request failed with HTTP {response.status_code}")
        if "text/html" in response.headers.get("Content-Type", ""):
            soup = BeautifulSoup(response.text, "html.parser")
            token = soup.select_one('meta[name="csrf-token"]')
            if token:
                self.session.headers["X-CSRF-Token"] = token["content"]
        return response

    def login(self, credentials):
        self.request("GET", "/login")
        token = self.session.headers.get("X-CSRF-Token")
        if not token:
            raise SourceError("Login form CSRF token missing")
        response = self.request("POST", "/login", data={
            "authenticity_token": token, "admin[email]": credentials["email"],
            "admin[password]": credentials["password"],
        }, headers={"Origin": BASE, "Referer": BASE + "/login"})
        if urlparse(response.url).path != "/dashboard":
            raise SourceError("Payboy sign-in did not reach the dashboard")

    def employee(self, employee_id):
        response = self.request("GET", f"/employees/{employee_id}.json", headers={
            "Accept": "application/json", "X-Requested-With": "XMLHttpRequest"})
        try:
            employee = response.json()["employee"]
        except (ValueError, KeyError) as exc:
            raise SourceError("Employee response is not valid JSON") from exc
        if str(employee.get("id")) != employee_id:
            raise SourceError("Employee response identity mismatch")
        return employee

    def export_leaves(self, start, end):
        page = self.request("GET", "/reports/leaves").text
        data = embedded_data(page)
        reports = [r for r in data.get("reports", []) if r.get("name") == TEMPLATE]
        if len(reports) != 1 or set(reports[0].get("columns", [])) != TEMPLATE_COLUMNS:
            raise SourceError("Restricted-field leave export template missing or changed")
        present = {str(e.get("value")) for e in data.get("employees", [])}
        if not set(EMPLOYEES).issubset(present):
            raise SourceError("Configured clinician missing from report employee list")
        before = {urlparse(url).path for url, _ in download_links(page)}
        params = {"report_id": reports[0]["id"], "period_range": "NaN", "dates": f"{start} to {end}",
                  "employee_ids[]": list(EMPLOYEES), "exclude_unpaid_leaves": "false",
                  "exclude_paid_leaves": "false", "approval_states[]": "approved", "from_employee_page": "false"}
        response = self.request("GET", "/reports/leaves/generate_report.xlsx", params=params)
        if response.content.startswith(b"PK"):
            return response.content
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            page = self.request("GET", "/reports/leaves").text
            candidates = [url for url, title in download_links(page)
                          if urlparse(url).path not in before and ("Leaves Report" in title or TEMPLATE in title)]
            if len(candidates) > 1:
                raise SourceError("Concurrent leave exports detected; refusing ambiguous download")
            if candidates:
                # Fresh unauthenticated request: never send Payboy cookies/CSRF to storage.
                try:
                    response = requests.get(candidates[0], timeout=60, allow_redirects=False)
                except requests.RequestException as exc:
                    raise SourceError("Report download failed") from exc
                if response.status_code != 200 or not response.content.startswith(b"PK"):
                    raise SourceError("Downloaded report is not an XLSX file")
                return response.content
            time.sleep(3)
        raise SourceError("Payboy export did not finish within three minutes")


def coverage(today):
    # Current month + following month, including complete history since opening.
    month = today.month + 1
    year = today.year + (month > 12)
    month = (month - 1) % 12 + 1
    return env("PAYBOY_HISTORY_START", "2026-01-01"), date(year, month, calendar.monthrange(year, month)[1]).isoformat()


def snapshot_rows(leaves, patterns, start, end, loaded_at, run_id):
    rows = []
    for kind, records in [("leave", leaves), ("work_pattern", patterns), ("manifest", [{
        "leave_count": len(leaves), "pattern_count": len(patterns), "clinician_count": len(EMPLOYEES),
        "clinical_capacity_verified": False,
    }])]:
        for record in records:
            payload = json.dumps(record, sort_keys=True, separators=(",", ":"))
            rows.append({"_loaded_at": loaded_at, "run_id": run_id, "record_type": kind,
                         "clinician_id": record.get("clinician_id"),
                         "source_id": record.get("source_id") or hashlib.sha256(payload.encode()).hexdigest(),
                         "coverage_start": start, "coverage_end": end, "payload": payload})
    return rows


def load_snapshot(rows, project, archive_bucket):
    from google.cloud import bigquery, storage
    # Publish the sanitised CSV archive first; the BQ manifest is the commit point.
    if archive_bucket:
        leaves = [json.loads(r["payload"]) for r in rows if r["record_type"] == "leave"]
        buf = io.StringIO()
        fields = ["clinician_id", "start_date", "end_date", "day_part", "amount_days", "reported_days_within_range", "approval_state"]
        writer = csv.DictWriter(buf, fieldnames=fields)
        writer.writeheader()
        writer.writerows(leaves)
        stamp, run_id = rows[0]["_loaded_at"][:10], rows[0]["run_id"]
        blob = storage.Client(project=project).bucket(archive_bucket).blob(f"{stamp[:7]}/{stamp}-{run_id}-leaves.csv")
        blob.upload_from_string(buf.getvalue(), content_type="text/csv", if_generation_match=0)
    client = bigquery.Client(project=project)
    config = bigquery.LoadJobConfig(write_disposition="WRITE_APPEND", schema=[
        bigquery.SchemaField("_loaded_at", "TIMESTAMP", mode="REQUIRED"),
        bigquery.SchemaField("run_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("record_type", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("clinician_id", "STRING"), bigquery.SchemaField("source_id", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("coverage_start", "DATE", mode="REQUIRED"),
        bigquery.SchemaField("coverage_end", "DATE", mode="REQUIRED"), bigquery.SchemaField("payload", "JSON", mode="REQUIRED"),
    ])
    client.load_table_from_json(rows, f"{project}.raw_payboy.snapshots_raw", job_config=config,
                                job_id="payboy_" + rows[0]["run_id"].replace("-", "")).result()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        credentials = json.loads(env("PAYBOY_LOGIN_JSON"))
        if not credentials.get("email") or not credentials.get("password"):
            raise ValueError("Login secret is missing required fields")
        project = env("BQ_PROJECT", "goji-bi")
        start, end = coverage(datetime.now(ZoneInfo("Asia/Singapore")).date())
        date.fromisoformat(start)
        if start > end:
            raise ValueError("Invalid coverage")
    except (ValueError, TypeError):
        log.error("Invalid Payboy configuration; credential values suppressed")
        return 1
    try:
        payboy = Payboy()
        payboy.login(credentials)
        names, patterns = {}, []
        for ident, clinician in EMPLOYEES.items():
            employee = payboy.employee(ident)
            name = employee.get("name")
            if not name or name in names:
                raise SourceError("Employee name mapping is missing or ambiguous")
            names[name] = clinician
            patterns.extend(extract_patterns(employee, clinician))
            del employee
        leaves = extract_leaves(payboy.export_leaves(start, end), names, start, end)
        rows = snapshot_rows(leaves, patterns, start, end, datetime.now(timezone.utc).isoformat(), str(uuid.uuid4()))
    except SourceError as exc:
        log.error("Source validation failed: %s", exc)
        return 3
    except Exception as exc:
        log.error("Source failed (%s); sensitive details suppressed", type(exc).__name__)
        return 3
    finally:
        credentials.clear()
    if os.environ.get("PAYBOY_DRY_RUN", "false").lower() == "true":
        log.info("Validated dry run: clinicians=%d leaves=%d patterns=%d coverage=%s..%s",
                 len(names), len(leaves), len(patterns), start, end)
        return 0
    try:
        load_snapshot(rows, project, os.environ.get("PAYBOY_EXPORT_BUCKET", ""))
    except Exception as exc:
        log.error("Archive/warehouse failed (%s); prior snapshot remains current", type(exc).__name__)
        return 2
    log.info("Payboy snapshot complete: clinicians=%d leaves=%d patterns=%d coverage=%s..%s run_id=%s",
             len(names), len(leaves), len(patterns), start, end, rows[0]["run_id"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
