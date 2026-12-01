import io
import json
from datetime import date
from unittest.mock import Mock

import openpyxl
import pytest
import main

START, END = '2026-01-01', '2027-01-31'


def workbook(rows=(), headers=main.LEAVE_HEADERS, period='1-JAN-2026 to 31-JAN-2027'):
    w = openpyxl.Workbook()
    w.active.append(['Period', period])
    w.active.append(list(headers))
    for row in rows:
        w.active.append(row)
    b = io.BytesIO()
    w.save(b)
    return b.getvalue()


def extract(rows=(), **kwargs):
    return main.extract_leaves(workbook(rows, **kwargs), {'Synthetic Clinician': 'PCL'}, START, END)


def test_half_day_and_calendar_days_are_distinct():
    rows = extract([
        ['Synthetic Clinician', 'Approved', '3-SEP-2026(Half Day, PM)', '-', .5, .5],
        ['Synthetic Clinician', 'Approved', '13-NOV-2026', '14-NOV-2026', 1, 2],
    ])
    assert rows[0]['day_part'] == 'pm'
    assert rows[0]['start_date'] == rows[0]['end_date']
    assert rows[1]['amount_days'] == 1
    assert rows[1]['reported_days_within_range'] == 2
    assert 'Synthetic Clinician' not in json.dumps(rows)


@pytest.mark.parametrize('row', [
    ['Other Person', 'Approved', '3-SEP-2026', '-', 1, 1],
    ['Synthetic Clinician', 'Pending', '3-SEP-2026', '-', 1, 1],
    ['Synthetic Clinician', 'Approved', '3-SEP-2026', '-', 'NaN', 1],
    ['Synthetic Clinician', 'Approved', '3-SEP-2026', '-', 1, 'Infinity'],
    ['Synthetic Clinician', 'Approved', '3-SEP-2026', '-', -1, 1],
    ['Synthetic Clinician', 'Approved', '3-SEP-2025', '-', 1, 1],
    ['Synthetic Clinician', 'Approved', '3-SEP-2026(Half Day, AM)', '4-SEP-2026', 1, 1],
])
def test_bad_rows_fail_entire_snapshot(row):
    with pytest.raises(main.SourceError):
        extract([row])


def test_missing_schema_and_wrong_period_fail():
    with pytest.raises(main.SourceError):
        extract(headers=['Employee Name'])
    with pytest.raises(main.SourceError):
        extract(period='1-SEP-2026 to 31-JAN-2027')


def test_duplicate_leave_fails():
    row = ['Synthetic Clinician', 'Approved', '3-SEP-2026', '-', 1, 1]
    with pytest.raises(main.SourceError):
        extract([row, row])


def test_empty_export_commits_manifest_so_cancelled_leave_disappears():
    assert extract() == []
    rows = main.snapshot_rows([], [], START, END, '2026-12-01T00:00:00Z', 'test-run')
    assert len(rows) == 1
    assert rows[0]['record_type'] == 'manifest'
    assert isinstance(rows[0]['payload'], dict)
    assert rows[0]['payload']['leave_count'] == 0


def test_personal_columns_are_not_retained():
    headers = (*main.LEAVE_HEADERS, 'Leave Reason', 'NRIC', 'Salary')
    result = extract([['Synthetic Clinician', 'Approved', '3-SEP-2026', '-', 1, 1,
                       'private medical text', 'identity document', 999999]], headers=headers)
    output = json.dumps(result)
    assert 'private' not in output and 'identity' not in output and '999999' not in output


def test_patterns_are_allowlisted_and_not_clinical_capacity():
    week = {f'{day}_is_workday': day not in ('saturday', 'sunday') for day in main.DAYS}
    week['private'] = 'secret'
    employee = {'salary': 999999, 'employment_periods': [{'hire_date': '2026-01-01', 'pay_schemes': [
        {'id': 1, 'start_date': '2026-01-01', 'schedule_based': True,
         'alternating_weeks': False, 'work_timing': week, 'salary': 999999}]}]}
    patterns = main.extract_patterns(employee, 'ICT')
    assert patterns[0]['schedule_based'] is True
    assert patterns[0]['clinical_capacity_verified'] is False
    assert '999999' not in json.dumps(patterns)
    assert 'secret' not in json.dumps(patterns)


def test_missing_patterns_fail():
    with pytest.raises(main.SourceError):
        main.extract_patterns({'employment_periods': []}, 'ICT')


def test_coverage_december_rolls_over(monkeypatch):
    monkeypatch.delenv('PAYBOY_HISTORY_START', raising=False)
    assert main.coverage(date(2026, 12, 1)) == (START, END)


def test_download_host_and_extension_allowlist():
    html = '<div id="nav-download-dropdown">' + ''.join(
        f'<a href="{url}">Leaves Report</a>' for url in [
            f'https://{main.DOWNLOAD_HOST}/report.xlsx?signature=abc',
            'https://evil.example/report.xlsx',
            f'http://{main.DOWNLOAD_HOST}/report.xlsx',
            f'https://{main.DOWNLOAD_HOST}/report.exe',
        ]) + '</div>'
    assert len(main.download_links(html)) == 1


def test_cross_origin_redirect_never_receives_session():
    client = main.Payboy()
    client.session = Mock()
    client.session.request.return_value = Mock(status_code=302, headers={'Location': 'https://evil.example/'})
    with pytest.raises(main.SourceError):
        client.request('POST', '/login', data={'password': 'synthetic'})
    client.session.get.assert_not_called()


def test_embedded_json_is_parsed_without_execution():
    assert main.embedded_data('<script>gon.reports = [{"id":1}]; gon.bad=alert(1);</script>') == {'reports': [{'id': 1}]}


def test_half_day_can_charge_zero_on_payroll_non_workday():
    rows = extract([["Synthetic Clinician", "Approved", "24-OCT-2026(Half Day, AM)", "-", 0, .5]])
    assert rows[0]["amount_days"] == 0
    assert rows[0]["day_part"] == "am"


def test_native_json_payloads_remain_objects_for_bigquery_load():
    leaves = extract([["Synthetic Clinician", "Approved", "3-SEP-2026", "-", 1, 1]])
    rows = main.snapshot_rows(leaves, [], START, END, "2026-12-01T00:00:00Z", "test")
    # load_table_from_json serialises each entire row; a string here becomes a
    # JSON string value in BQ, making JSON_VALUE(payload, '$.field') return NULL.
    wire_rows = [json.loads(json.dumps(row)) for row in rows]
    assert wire_rows[0]["payload"]["clinician_id"] == "PCL"
    assert wire_rows[-1]["payload"]["leave_count"] == 1
