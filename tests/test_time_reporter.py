"""Unit tests for the pure functions in src.time_reporter."""
from __future__ import annotations

import pytest

from src.time_reporter import (
    _normalize_date,
    _normalize_time,
    daily_totals,
    load_time_log_sheet,
    price_rows,
    shift_hours,
    summarize,
)


# ---------------------------------------------------------------- shift_hours
#
# The report used to total the raw clock span -- 8.17 h for 08:55-17:05, and
# -17 h for a shift past midnight -- a fourth rule beside the three the clock,
# the dashboard and fill-hours share. It now counts what the sheet counts.

class TestShiftHours:
    def _row(self, clock_in, clock_out, **extra):
        return {"employee_id": "001", "date": "2026-05-11",
                "clock_in": clock_in, "clock_out": clock_out, **extra}

    def test_basic_full_hours(self):
        assert shift_hours(self._row("09:00", "17:00")) == 8.0

    def test_rounds_like_the_pay_rule(self):
        # 8h10m pays 8, as the clock writes it; 8.17 was a figure no payslip
        # ever carried.
        assert shift_hours(self._row("08:55", "17:05")) == 8.0
        assert shift_hours(self._row("09:00", "17:40")) == 9.0

    def test_zero_when_same(self):
        assert shift_hours(self._row("10:30", "10:30")) == 0.0

    def test_short_shift_pays_nothing_under_40_minutes(self):
        assert shift_hours(self._row("12:00", "12:30")) == 0.0

    def test_counts_through_midnight(self):
        # This was -17 h, and dragged the employee's week down with it.
        assert shift_hours(self._row("20:00", "03:00")) == 7.0

    def test_a_sheet_total_outranks_the_clock(self):
        # Total_hours is the record. Live row 27 reads 5 against a clock that
        # says 6h26m; the report says what the sheet and the dashboard say.
        assert shift_hours(self._row("17:04", "23:30", hours=5.0)) == 5.0

    def test_refuses_a_span_the_clock_would_not_total(self):
        with pytest.raises(ValueError, match="12 h"):
            shift_hours(self._row("02:26", "16:58"))


class TestPriceRows:
    def test_skips_and_counts_rows_with_no_total(self):
        rows = [
            {"employee_id": "001", "date": "2026-05-11", "clock_in": "09:00", "clock_out": "17:00"},
            {"employee_id": "001", "date": "2026-05-12", "clock_in": "02:26", "clock_out": "16:58"},
        ]
        priced, skipped = price_rows(rows)
        assert [r["hours"] for r in priced] == [8.0]
        assert skipped == 1


# ---------------------------------------------------------------- _normalize_date

class TestNormalizeDate:
    def test_iso_passes_through(self):
        assert _normalize_date("2026-05-11") == "2026-05-11"

    def test_us_format_converted(self):
        assert _normalize_date("05/11/2026") == "2026-05-11"

    def test_strips_whitespace(self):
        assert _normalize_date("  2026-05-11  ") == "2026-05-11"

    def test_invalid_raises(self):
        with pytest.raises(ValueError, match="unrecognized date format"):
            _normalize_date("not a date")

    def test_ambiguous_dot_format_raises(self):
        # We deliberately don't accept 2026.05.11 — keep the surface small.
        with pytest.raises(ValueError):
            _normalize_date("2026.05.11")


# ---------------------------------------------------------------- _normalize_time

class TestNormalizeTime:
    def test_24h_passes_through(self):
        assert _normalize_time("17:05") == "17:05"

    def test_12h_am(self):
        assert _normalize_time("08:55 AM") == "08:55"

    def test_12h_pm(self):
        assert _normalize_time("05:05 PM") == "17:05"

    def test_12h_no_space(self):
        assert _normalize_time("10:40AM") == "10:40"

    def test_12h_with_periods(self):
        # Tolerate A.M. / P.M. notation
        assert _normalize_time("10:40 A.M.") == "10:40"
        assert _normalize_time("3:15 P.M.") == "15:15"

    def test_case_insensitive(self):
        assert _normalize_time("10:40 am") == "10:40"
        assert _normalize_time("10:40 pm") == "22:40"

    def test_with_seconds_as_the_live_sheet_shows_them(self):
        # The clock's cells display as 6:12:00 PM. Without this the report
        # died on the first row of the live sheet.
        assert _normalize_time("6:12:00 PM") == "18:12"
        assert _normalize_time("18:12:00") == "18:12"

    def test_invalid_raises(self):
        with pytest.raises(ValueError, match="unrecognized time format"):
            _normalize_time("noon")


# ---------------------------------------------------------------- summarize

class TestSummarize:
    def _row(self, **kwargs):
        return {
            "employee_id": "001",
            "date": "2026-05-11",
            "clock_in": "09:00",
            "clock_out": "17:00",
            **kwargs,
        }

    def test_groups_by_employee_id(self):
        time_log = [
            self._row(employee_id="001", date="2026-05-11"),
            self._row(employee_id="001", date="2026-05-12"),
            self._row(employee_id="002", date="2026-05-11"),
        ]
        result = summarize(time_log, employees=[])
        assert len(result) == 2
        by_id = {s["employee_id"]: s for s in result}
        assert by_id["001"]["days_worked"] == 2
        assert by_id["002"]["days_worked"] == 1

    def test_sorts_by_total_hours_desc(self):
        time_log = [
            self._row(employee_id="001", clock_in="09:00", clock_out="11:00"),  # 2h
            self._row(employee_id="002", clock_in="09:00", clock_out="17:00"),  # 8h
            self._row(employee_id="003", clock_in="09:00", clock_out="14:00"),  # 5h
        ]
        result = summarize(time_log, employees=[])
        assert [s["employee_id"] for s in result] == ["002", "003", "001"]

    def test_resolves_employee_name_from_master(self):
        employees = [
            {"employee_id": "001", "first_name": "Ada", "last_name": "Lovelace"}
        ]
        result = summarize([self._row(employee_id="001")], employees)
        assert result[0]["name"] == "Ada Lovelace"

    def test_unmatched_employee_falls_back_to_id(self):
        # When emp_id has no master entry, name should equal the id itself
        # (so Sheets-source rows keyed by name display the name, not "Unknown").
        result = summarize([self._row(employee_id="Ivan")], employees=[])
        assert result[0]["name"] == "Ivan"

    def test_computes_avg_per_day(self):
        time_log = [
            self._row(date="2026-05-11", clock_in="09:00", clock_out="17:00"),  # 8
            self._row(date="2026-05-12", clock_in="09:00", clock_out="13:00"),  # 4
        ]
        result = summarize(time_log, employees=[])
        s = result[0]
        assert s["total_hours"] == 12.0
        assert s["days_worked"] == 2
        assert s["avg_hours"] == 6.0

    def test_empty_input(self):
        assert summarize([], employees=[]) == []

    def test_entries_sorted_chronologically(self):
        time_log = [
            self._row(date="2026-05-15"),
            self._row(date="2026-05-11"),
            self._row(date="2026-05-13"),
        ]
        result = summarize(time_log, employees=[])
        dates = [e["date"] for e in result[0]["entries"]]
        assert dates == ["2026-05-11", "2026-05-13", "2026-05-15"]


# ---------------------------------------------------------------- daily_totals

class TestDailyTotals:
    def test_empty_input(self):
        assert daily_totals([]) == []

    def test_single_day(self):
        time_log = [
            {"employee_id": "001", "date": "2026-05-11", "clock_in": "09:00", "clock_out": "17:00"},
        ]
        result = daily_totals(time_log)
        assert result == [{"date": "2026-05-11", "hours": 8.0}]

    def test_aggregates_across_employees_same_day(self):
        time_log = [
            {"employee_id": "001", "date": "2026-05-11", "clock_in": "09:00", "clock_out": "17:00"},
            {"employee_id": "002", "date": "2026-05-11", "clock_in": "10:00", "clock_out": "14:00"},
        ]
        result = daily_totals(time_log)
        assert result == [{"date": "2026-05-11", "hours": 12.0}]

    def test_fills_date_gaps_with_zero(self):
        # Mon and Wed only — Tue should be filled with 0.
        time_log = [
            {"employee_id": "001", "date": "2026-05-11", "clock_in": "09:00", "clock_out": "17:00"},
            {"employee_id": "001", "date": "2026-05-13", "clock_in": "09:00", "clock_out": "17:00"},
        ]
        result = daily_totals(time_log)
        assert result == [
            {"date": "2026-05-11", "hours": 8.0},
            {"date": "2026-05-12", "hours": 0.0},
            {"date": "2026-05-13", "hours": 8.0},
        ]

    def test_sorted_chronologically(self):
        time_log = [
            {"employee_id": "001", "date": "2026-05-13", "clock_in": "09:00", "clock_out": "17:00"},
            {"employee_id": "001", "date": "2026-05-11", "clock_in": "09:00", "clock_out": "17:00"},
        ]
        result = daily_totals(time_log)
        assert [d["date"] for d in result] == ["2026-05-11", "2026-05-12", "2026-05-13"]


# ---------------------------------------------------------------- load_time_log_sheet adapter

class _StubClient:
    """Stand-in for SheetsClient — returns canned rows / titles, no network."""

    def __init__(self, rows, worksheet_title="Sheet1"):
        self.rows = rows
        self._title = worksheet_title

    def get_worksheet_title(self, spreadsheet_id, gid):
        return self._title

    def read_sheet(self, spreadsheet_id, worksheet=None):
        return self.rows


class TestLoadTimeLogSheet:
    def test_normalizes_practice1_shape(self):
        client = _StubClient(rows=[
            {"Date": "05/11/2026", "Employee": "Ivan", "Time_in": "08:30 AM",
             "Time_out": "05:00 PM", "Total_hours": 8},
        ])
        employees = [{"employee_id": "001", "first_name": "Ivan", "last_name": "Quinola"}]
        rows, skipped = load_time_log_sheet(client, "sid", 0, employees)
        assert skipped == 0
        assert len(rows) == 1
        assert rows[0] == {
            "employee_id": "001",
            "date": "2026-05-11",
            "clock_in": "08:30",
            "clock_out": "17:00",
            "hours": 8.0,
        }

    def test_reads_the_live_sheet_formats(self):
        # Seconds on the clock's own cells, ISO and US dates side by side --
        # all on the live sheet. The first of them used to crash the report.
        client = _StubClient(rows=[
            {"Date": "08/17/2026", "Employee": "Ivan", "Time_in": "6:12:00 PM",
             "Time_out": "11:00:00 PM", "Total_hours": 5},
            {"Date": "2026-09-29", "Employee": "Ivan", "Time_in": "7:12:00 PM",
             "Time_out": "11:01 PM", "Total_hours": 4},
        ])
        rows, skipped = load_time_log_sheet(client, "sid", 0, employees=[])
        assert skipped == 0
        assert [(r["clock_in"], r["hours"]) for r in rows] == [("18:12", 5.0), ("19:12", 4.0)]

    def test_counts_the_sheets_figure_not_the_clocks(self):
        # Live row 27: the clock says 6h26m, the sheet says 5. The report
        # must total what the dashboard totals.
        client = _StubClient(rows=[
            {"Date": "2026-10-05", "Employee": "Ivan", "Time_in": "5:04:00 PM",
             "Time_out": "11:30:00 PM", "Total_hours": 5},
        ])
        rows, _ = load_time_log_sheet(client, "sid", 0, employees=[])
        assert rows[0]["hours"] == 5.0

    def test_never_derives_a_blank_total(self):
        # A blank Total_hours stays blank: deriving it from the clock is what
        # once billed a shift twice. The row is left out and counted, and the
        # dashboard's Data Health page names it.
        client = _StubClient(rows=[
            {"Date": "11/01/2026", "Employee": "Ivan", "Time_in": "4:00 PM",
             "Time_out": "9:00 PM", "Total_hours": ""},
            {"Date": "2026-10-21", "Employee": "Jeremy", "Time_in": "10:13:00 PM",
             "Time_out": "9:06:00 PM", "Total_hours": ""},
            {"Date": "2026-10-22", "Employee": "Ivan", "Time_in": "6:00 PM",
             "Time_out": "11:00 PM", "Total_hours": "n/a"},
        ])
        rows, skipped = load_time_log_sheet(client, "sid", 0, employees=[])
        assert rows == []
        assert skipped == 3

    def test_counts_a_written_zero(self):
        # The clock writes 0 for a shift under 40 minutes. It is a figure.
        client = _StubClient(rows=[
            {"Date": "2026-10-22", "Employee": "Ivan", "Time_in": "6:00 PM",
             "Time_out": "6:20 PM", "Total_hours": 0},
        ])
        rows, skipped = load_time_log_sheet(client, "sid", 0, employees=[])
        assert skipped == 0
        assert rows[0]["hours"] == 0.0

    def test_skips_rows_missing_time_out(self):
        client = _StubClient(rows=[
            {"Date": "05/11/2026", "Employee": "Ivan", "Time_in": "08:30 AM", "Time_out": ""},
            {"Date": "05/11/2026", "Employee": "Daniel", "Time_in": "", "Time_out": "05:00 PM"},
            {"Date": "05/11/2026", "Employee": "Ivan", "Time_in": "08:30 AM", "Time_out": "05:00 PM",
             "Total_hours": 8},
        ])
        rows, skipped = load_time_log_sheet(client, "sid", 0, employees=[])
        assert skipped == 2
        assert len(rows) == 1

    def test_unmatched_employee_name_passes_through(self):
        # No match in employees -> use the raw name as employee_id.
        client = _StubClient(rows=[
            {"Date": "05/11/2026", "Employee": "Mystery", "Time_in": "09:00 AM",
             "Time_out": "05:00 PM", "Total_hours": 8},
        ])
        rows, _ = load_time_log_sheet(client, "sid", 0, employees=[])
        assert rows[0]["employee_id"] == "Mystery"

    def test_employee_name_match_is_case_insensitive(self):
        client = _StubClient(rows=[
            {"Date": "05/11/2026", "Employee": "IVAN", "Time_in": "09:00 AM",
             "Time_out": "05:00 PM", "Total_hours": 8},
        ])
        employees = [{"employee_id": "001", "first_name": "Ivan", "last_name": "Q"}]
        rows, _ = load_time_log_sheet(client, "sid", 0, employees)
        assert rows[0]["employee_id"] == "001"

    def test_empty_sheet_returns_empty(self):
        client = _StubClient(rows=[])
        rows, skipped = load_time_log_sheet(client, "sid", 0, employees=[])
        assert rows == []
        assert skipped == 0
