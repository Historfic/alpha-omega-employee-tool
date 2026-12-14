"""One pay rule, three copies -- held to one set of cases.

`payable_hours` here, `expectedShiftHours` in alpha-omega-dashboard-v2 and
`computeTotalHours` in the n8n Decide node have drifted before: this copy kept
deducting a break after the others stopped, and both repos accepted 16-hour
spans the clock refuses past 12. Each drift had fill-hours and the dashboard
giving different answers about the same row. So the rule is written down once,
as cases, in tests/fixtures/pay-rule.cases.json -- an identical copy of the
dashboard's -- and this copy is held to every one of them. (The dashboard's
suite runs the Decide node's own code against the same cases.)
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.hours_writer import (
    MAX_SHIFT_HOURS,
    ROUND_UP_AT_MINUTES,
    build_plan,
    payable_hours,
)

FIXTURE = Path(__file__).parent / "fixtures" / "pay-rule.cases.json"
RULE = json.loads(FIXTURE.read_text(encoding="utf-8"))

# The sibling repo, when it is checked out beside this one. CI has only this
# repo, so the cross-repo check skips there rather than fails.
DASHBOARD_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "alpha-omega-dashboard-v2"
    / "tests"
    / "fixtures"
    / "pay-rule.cases.json"
)

HEADER = ["Date", "Employee", "Time_in", "Time_out", "Total_hours"]


def _label(case: dict) -> str:
    return f"{case['in']!r}->{case['out']!r}"


def test_uses_the_shared_constants():
    assert ROUND_UP_AT_MINUTES == RULE["roundUpAtMinutes"]
    assert MAX_SHIFT_HOURS * 60 == RULE["maxShiftMinutes"]


@pytest.mark.parametrize("case", RULE["cases"], ids=_label)
def test_payable_hours_matches_the_shared_case(case):
    assert payable_hours(case["in"], case["out"]) == case["hours"], case["why"]


@pytest.mark.parametrize(
    "case", [c for c in RULE["cases"] if c["out"]], ids=_label
)
def test_fill_hours_writes_the_case_or_reports_it(case):
    # The write-back is the rule applied to a blank cell: it writes exactly
    # the case's figure, or -- where the case has none -- writes nothing and
    # says so, the same row the dashboard flags as missing.
    rows = [HEADER, ["12/10/2026", "Ivan", case["in"], case["out"], ""]]
    updates, skipped = build_plan(rows)
    if case["hours"] is None:
        assert updates == []
        assert len(skipped) == 1
    else:
        assert [u.proposed for u in updates] == [case["hours"]]
        assert skipped == []


@pytest.mark.skipif(not DASHBOARD_FIXTURE.exists(), reason="dashboard repo not beside this one")
def test_the_dashboards_copy_of_the_cases_is_identical():
    # Two copies of a contract is one more than it should be; this is what
    # keeps them one contract. Edit both files together. Compared as text, so
    # a checkout that turned one copy's line endings into CRLF is not drift.
    assert DASHBOARD_FIXTURE.read_text(encoding="utf-8") == FIXTURE.read_text(encoding="utf-8")
