"""Generate the weekly time-tracking HTML report.

Reads a time-log CSV (columns: employee_id, date, clock_in, clock_out) or the
live sheet, and an employees CSV (columns: employee_id, first_name, last_name,
email), then renders a per-employee summary to `output/weekly_report.html`.

The hours are the ones the rest of the system counts. From the sheet that is
Total_hours itself, as on the dashboard; from a CSV, which has no total, it is
the pay rule in `hours_writer.payable_hours`. This report once totalled the
raw clock span instead -- a fourth rule, which put 8.17 h where the payslip
said 8 and summed a shift past midnight as -17 h.
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

from jinja2 import Template

from src.hours_writer import MAX_SHIFT_HOURS, payable_hours

DEFAULT_TIME_LOG_CSV = "data/time_log.csv"
DEFAULT_EMPLOYEES_CSV = "data/employees.csv"
DEFAULT_HTML = "output/weekly_report.html"

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_BAD_INPUT = 2


def load_csv(path: str | os.PathLike[str]) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def shift_hours(row: dict) -> float:
    """The hours one row counts for.

    A row read from the sheet carries its Total_hours as `hours`, and that is
    the record. Otherwise the pay rule is applied to the clock times; a span
    it gives no total for raises, since inventing one is how a shift was once
    billed twice.
    """
    if row.get("hours") is not None:
        return float(row["hours"])
    hours = payable_hours(
        _normalize_time(row["clock_in"]), _normalize_time(row["clock_out"])
    )
    if hours is None:
        raise ValueError(
            f"no total for {row.get('date')} {row.get('employee_id')}: clock times "
            f"{row['clock_in']!r} -> {row['clock_out']!r} are over "
            f"{MAX_SHIFT_HOURS} h apart"
        )
    return hours


def price_rows(rows: Iterable[dict]) -> tuple[list[dict], int]:
    """Give each CSV row its hours under the pay rule.

    A row the rule gives no total for is left out and counted, the way
    fill-hours reports and skips it, rather than failing the whole report.
    Returns (rows, skipped_count).
    """
    priced: list[dict] = []
    skipped = 0
    for row in rows:
        try:
            priced.append({**row, "hours": shift_hours(row)})
        except ValueError as exc:
            log.warning("skipped: %s", exc)
            skipped += 1
    return priced, skipped


def _normalize_date(value: str) -> str:
    """Accept either ISO (YYYY-MM-DD) or US (MM/DD/YYYY) — return ISO."""
    s = value.strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"unrecognized date format: {value!r}")


def _normalize_time(value: str) -> str:
    """Accept 24h ('17:05') or 12h with AM/PM ('5:05 PM') — return 24h HH:MM."""
    s = value.strip().upper().replace(".", "")  # tolerate 'A.M.' / 'P.M.'
    # With seconds too: the clock's cells display as '6:12:00 PM', and the
    # report used to die on the first row of the live sheet.
    for fmt in ("%H:%M", "%I:%M %p", "%I:%M%p", "%H:%M:%S", "%I:%M:%S %p", "%I:%M:%S%p"):
        try:
            return datetime.strptime(s, fmt).strftime("%H:%M")
        except ValueError:
            continue
    raise ValueError(f"unrecognized time format: {value!r}")


def load_time_log_sheet(
    client,
    spreadsheet_id: str,
    gid: int | None,
    employees: list[dict[str, str]],
) -> tuple[list[dict[str, str]], int]:
    """Fetch the Practice 1 time log from a Google Sheet and adapt it.

    Practice 1 columns:  Date | Employee | Time_in | Time_out | Total_hours
    Internal shape:      employee_id, date, clock_in, clock_out, hours

    `Employee` is matched against employees' first_name (case-insensitive).
    Unmatched names pass through as-is so they still appear in the report.
    Rows missing Time_in or Time_out (active sessions) are skipped.

    `hours` is Total_hours, the record, exactly as the dashboard totals it. A
    closed row whose Total_hours is blank or not a number is skipped and
    counted, never derived from the clock times -- that fabrication once
    billed a shift twice. The dashboard's Data Health page names those rows.

    Returns (rows, skipped_count).
    """
    if gid is None:
        raw_rows = client.read_sheet(spreadsheet_id)
    else:
        title = client.get_worksheet_title(spreadsheet_id, gid)
        log.debug("resolved gid=%s to worksheet title %r", gid, title)
        raw_rows = client.read_sheet(spreadsheet_id, title)

    name_to_id: dict[str, str] = {}
    for emp in employees:
        first = str(emp.get("first_name", "")).strip().lower()
        if first:
            name_to_id[first] = str(emp["employee_id"])

    adapted: list[dict[str, str]] = []
    skipped = 0
    for row in raw_rows:
        time_in = str(row.get("Time_in", "")).strip()
        time_out = str(row.get("Time_out", "")).strip()
        if not time_in or not time_out:
            skipped += 1
            continue

        try:
            hours = float(str(row.get("Total_hours", "")).strip())
        except ValueError:
            skipped += 1
            continue
        if hours < 0:
            skipped += 1
            continue

        emp_value = str(row.get("Employee", "")).strip()
        emp_id = name_to_id.get(emp_value.lower(), emp_value)

        adapted.append(
            {
                "employee_id": emp_id,
                "date": _normalize_date(str(row.get("Date", ""))),
                "clock_in": _display_time(time_in),
                "clock_out": _display_time(time_out),
                "hours": hours,
            }
        )
    return adapted, skipped


def _display_time(value: str) -> str:
    """24-hour HH:MM where the cell can be read, else the cell as typed.

    Only shown, never counted -- the row's hours come from Total_hours -- so
    an odd clock time is no reason to drop a recorded shift from the report.
    """
    try:
        return _normalize_time(value)
    except ValueError:
        return value.strip()


def summarize(
    time_log: Iterable[dict[str, str]],
    employees: Iterable[dict[str, str]],
) -> list[dict]:
    """Aggregate entries by employee and return rows for the report."""
    by_id: dict[str, dict[str, str]] = {e["employee_id"]: e for e in employees}

    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in time_log:
        hours = shift_hours(row)
        grouped[row["employee_id"]].append(
            {
                "date": row["date"],
                "clock_in": row["clock_in"],
                "clock_out": row["clock_out"],
                "hours": hours,
            }
        )

    summaries = []
    for emp_id, entries in grouped.items():
        emp = by_id.get(emp_id, {})
        total = round(sum(e["hours"] for e in entries), 2)
        entries.sort(key=lambda e: e["date"])
        summaries.append(
            {
                "employee_id": emp_id,
                "name": f"{emp.get('first_name', '')} {emp.get('last_name', '')}".strip()
                or emp_id,
                "email": emp.get("email", ""),
                "days_worked": len(entries),
                "total_hours": total,
                "avg_hours": round(total / len(entries), 2) if entries else 0.0,
                "entries": entries,
            }
        )

    summaries.sort(key=lambda s: s["total_hours"], reverse=True)
    return summaries


def daily_totals(time_log: Iterable[dict[str, str]]) -> list[dict]:
    """Aggregate total hours across all employees, per calendar day.

    Fills any gaps in the date range with 0 so the line chart doesn't skip days.
    """
    by_date: dict[str, float] = defaultdict(float)
    for row in time_log:
        by_date[row["date"]] += shift_hours(row)

    if not by_date:
        return []

    dates = sorted(by_date.keys())
    start = datetime.strptime(dates[0], "%Y-%m-%d").date()
    end = datetime.strptime(dates[-1], "%Y-%m-%d").date()

    result: list[dict] = []
    current = start
    while current <= end:
        key = current.isoformat()
        result.append({"date": key, "hours": round(by_date.get(key, 0.0), 2)})
        current += timedelta(days=1)
    return result


REPORT_TEMPLATE = Template("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Weekly Time Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>
  :root {
    --bg: #f5f7fa;
    --card: #ffffff;
    --border: #e3e7ec;
    --text: #1f2933;
    --muted: #5f6b7a;
    --accent: #3b82f6;
    --accent-soft: rgba(59, 130, 246, 0.12);
    --shadow-sm: 0 1px 2px rgba(15, 23, 42, 0.04);
    --shadow-md: 0 4px 12px rgba(15, 23, 42, 0.08);
    --row-hover: rgba(59, 130, 246, 0.05);
  }
  /* Manual theme override (set via JS); falls back to OS preference below. */
  :root[data-theme="dark"] {
    --bg: #0b1220;
    --card: #131c2e;
    --border: #243046;
    --text: #e6edf6;
    --muted: #94a3b8;
    --accent: #60a5fa;
    --accent-soft: rgba(96, 165, 250, 0.18);
    --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.4);
    --shadow-md: 0 4px 14px rgba(0, 0, 0, 0.5);
    --row-hover: rgba(96, 165, 250, 0.08);
  }
  * { box-sizing: border-box; }
  body {
    font-family: -apple-system, Segoe UI, Helvetica, Arial, sans-serif;
    margin: 0; padding: 2rem; background: var(--bg); color: var(--text);
    -webkit-font-smoothing: antialiased;
  }
  header { margin-bottom: 1.5rem; display: flex; justify-content: space-between; align-items: flex-start; gap: 1rem; flex-wrap: wrap; }
  header h1 { margin: 0 0 0.25rem; font-size: 1.5rem; letter-spacing: -0.01em; }
  header .meta { color: var(--muted); font-size: 0.9rem; }

  .controls {
    display: flex; gap: 0.5rem; align-items: center; flex-wrap: wrap;
    background: var(--card); border: 1px solid var(--border);
    border-radius: 8px; padding: 0.4rem 0.6rem; box-shadow: var(--shadow-sm);
  }
  .controls label { color: var(--muted); font-size: 0.8rem; margin-right: 0.15rem; }
  .controls input[type="date"] {
    background: transparent; color: var(--text); border: 1px solid var(--border);
    border-radius: 5px; padding: 0.25rem 0.4rem; font: inherit; font-size: 0.85rem;
    color-scheme: light dark;
  }
  .controls button {
    background: transparent; color: var(--text); border: 1px solid var(--border);
    border-radius: 5px; padding: 0.25rem 0.55rem; font-size: 1rem; cursor: pointer;
    line-height: 1; transition: background 0.12s ease, border-color 0.12s ease;
  }
  .controls button:hover { background: var(--accent-soft); border-color: var(--accent-soft); }
  .controls .reset {
    font-size: 0.8rem; padding: 0.3rem 0.5rem;
    color: var(--muted);
  }

  /* Sort indicator on table headers */
  th.sortable { cursor: pointer; user-select: none; position: relative; padding-right: 1.2rem; }
  th.sortable::after { content: ""; position: absolute; right: 0.5rem; top: 50%; opacity: 0.3; font-size: 0.7rem; }
  th.sortable[data-sort="asc"]::after { content: "▲"; opacity: 1; color: var(--accent); }
  th.sortable[data-sort="desc"]::after { content: "▼"; opacity: 1; color: var(--accent); }
  th.sortable:hover { color: var(--text); }

  .kpis {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 1rem;
    margin-bottom: 1.5rem;
  }
  .kpi {
    background: var(--card); border: 1px solid var(--border);
    border-radius: 10px; padding: 1rem 1.25rem;
    box-shadow: var(--shadow-sm);
    transition: transform 0.15s ease, box-shadow 0.15s ease, border-color 0.15s ease;
  }
  .kpi:hover {
    transform: translateY(-2px); box-shadow: var(--shadow-md);
    border-color: var(--accent-soft);
  }
  .kpi .label { color: var(--muted); font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.06em; }
  .kpi .value { font-size: 1.7rem; font-weight: 600; margin-top: 0.3rem; font-variant-numeric: tabular-nums; letter-spacing: -0.01em; }
  .kpi .sub { color: var(--muted); font-size: 0.8rem; margin-top: 0.15rem; }

  .card {
    background: var(--card); border: 1px solid var(--border);
    border-radius: 10px; padding: 1rem 1.25rem; margin-bottom: 1.25rem;
    box-shadow: var(--shadow-sm);
  }
  .card h2 { margin: 0 0 0.75rem; font-size: 0.85rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.06em; font-weight: 600; }

  .chart-wrap { position: relative; height: 260px; }

  details.employee { border-top: 1px solid var(--border); padding: 0.85rem 0; }
  details.employee:first-of-type { border-top: none; padding-top: 0.25rem; }
  details.employee:last-of-type { padding-bottom: 0.25rem; }
  details.employee > summary {
    list-style: none; cursor: pointer; outline: none;
    display: flex; justify-content: space-between; align-items: baseline;
    gap: 1rem; flex-wrap: wrap; padding: 0.25rem 0;
    border-radius: 6px; transition: background 0.12s ease;
  }
  details.employee > summary::-webkit-details-marker { display: none; }
  details.employee > summary::before {
    content: "▸"; color: var(--muted); margin-right: 0.5rem;
    display: inline-block; transition: transform 0.15s ease;
    font-size: 0.85rem;
  }
  details.employee[open] > summary::before { transform: rotate(90deg); }
  details.employee > summary:hover { background: var(--row-hover); }
  details.employee .name { font-size: 1.05rem; font-weight: 600; }
  details.employee .id { color: var(--muted); font-weight: normal; font-size: 0.85rem; margin-left: 0.4rem; }
  details.employee .stats { color: var(--muted); font-size: 0.9rem; }
  details.employee .stats strong { color: var(--text); }
  details.employee table { margin-top: 0.75rem; margin-left: 1.5rem; }

  table { border-collapse: collapse; width: calc(100% - 1.5rem); max-width: 640px; }
  th, td { text-align: left; padding: 0.4rem 0.7rem; border-bottom: 1px solid var(--border); font-size: 0.9rem; }
  th { background: transparent; font-weight: 600; color: var(--muted); font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.05em; }
  tr { transition: background 0.1s ease; }
  tbody tr:hover { background: var(--row-hover); }
  td.hours { text-align: right; font-variant-numeric: tabular-nums; }
</style>
</head>
<body>
<header>
  <div>
    <h1>Weekly Time Dashboard</h1>
    <div class="meta">
      Generated {{ generated_at }}
      {% if date_range %} &middot; <span id="rangeMeta">{{ date_range }}</span>{% endif %}
    </div>
  </div>
  <div class="controls" role="toolbar" aria-label="Dashboard controls">
    <label for="dateFrom">From</label>
    <input type="date" id="dateFrom" value="{{ min_date }}" min="{{ min_date }}" max="{{ max_date }}">
    <label for="dateTo">To</label>
    <input type="date" id="dateTo" value="{{ max_date }}" min="{{ min_date }}" max="{{ max_date }}">
    <button class="reset" id="resetRange" type="button" title="Reset to full range">Reset</button>
    <button id="themeToggle" type="button" aria-label="Toggle theme">🌗</button>
  </div>
</header>

<section class="kpis">
  <div class="kpi">
    <div class="label">Total hours</div>
    <div class="value" id="kpiTotal">{{ "%.2f"|format(grand_total) }}</div>
    <div class="sub" id="kpiTotalSub">across {{ summaries|length }} employee(s)</div>
  </div>
  <div class="kpi">
    <div class="label">Avg hours / employee</div>
    <div class="value" id="kpiAvg">{{ "%.2f"|format(avg_per_employee) }}</div>
    <div class="sub" id="kpiAvgSub">{{ total_entries }} entries logged</div>
  </div>
  <div class="kpi">
    <div class="label">Busiest day</div>
    <div class="value" id="kpiBusiest">{{ "%.2f"|format(busiest.hours) }}</div>
    <div class="sub" id="kpiBusiestSub">{{ busiest.date or "—" }}</div>
  </div>
  <div class="kpi">
    <div class="label">Top performer</div>
    <div class="value" id="kpiTop">{{ summaries[0].name if summaries else "—" }}</div>
    <div class="sub" id="kpiTopSub">{{ "%.2f"|format(summaries[0].total_hours) if summaries else 0 }} h</div>
  </div>
</section>

<section class="card">
  <h2>Hours per day</h2>
  <div class="chart-wrap"><canvas id="dailyChart"></canvas></div>
</section>

<section class="card">
  <h2>Per-employee breakdown</h2>
  <div id="employeeList">
  {% for s in summaries %}
  <details class="employee"{% if loop.first %} open{% endif %}>
    <summary>
      <div><span class="name">{{ s.name }}</span><span class="id">#{{ s.employee_id }}</span></div>
      <div class="stats">
        <strong>{{ "%.2f"|format(s.total_hours) }} h</strong> &middot;
        {{ s.days_worked }} day(s) &middot;
        avg {{ "%.2f"|format(s.avg_hours) }} h/day
      </div>
    </summary>
    <table>
      <thead><tr>
        <th class="sortable" data-key="date">Date</th>
        <th class="sortable" data-key="clock_in">In</th>
        <th class="sortable" data-key="clock_out">Out</th>
        <th class="sortable hours" data-key="hours">Hours</th>
      </tr></thead>
      <tbody>
      {% for e in s.entries %}
        <tr>
          <td>{{ e.date }}</td>
          <td>{{ e.clock_in }}</td>
          <td>{{ e.clock_out }}</td>
          <td class="hours">{{ "%.2f"|format(e.hours) }}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
  </details>
  {% endfor %}
  </div>
</section>

<script>
  // ----- Data from Python -----
  const ALL_ENTRIES = {{ all_entries|tojson }};
  const MIN_DATE = {{ min_date|tojson }};
  const MAX_DATE = {{ max_date|tojson }};

  // ----- Theme management -----
  const themeBtn = document.getElementById('themeToggle');
  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    themeBtn.textContent = theme === 'dark' ? '☀️' : '🌙';
    themeBtn.title = theme === 'dark' ? 'Switch to light' : 'Switch to dark';
  }
  function initTheme() {
    const stored = localStorage.getItem('theme');
    const osDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    applyTheme(stored || (osDark ? 'dark' : 'light'));
  }
  themeBtn.addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    localStorage.setItem('theme', next);
    applyTheme(next);
    render(filterEntries()); // chart colors are theme-aware — re-render
  });
  initTheme();

  // ----- Aggregation (mirrors Python summarize/daily_totals) -----
  function filterEntries() {
    const from = document.getElementById('dateFrom').value;
    const to = document.getElementById('dateTo').value;
    return ALL_ENTRIES.filter(e => e.date >= from && e.date <= to);
  }
  function computeSummaries(entries) {
    const grouped = {};
    for (const e of entries) {
      (grouped[e.employee_id] ||= { id: e.employee_id, name: e.name, entries: [] }).entries.push(e);
    }
    const summaries = Object.values(grouped).map(g => {
      g.entries.sort((a, b) => a.date.localeCompare(b.date));
      const total = g.entries.reduce((s, e) => s + e.hours, 0);
      return {
        id: g.id, name: g.name, entries: g.entries,
        total_hours: +total.toFixed(2),
        days_worked: g.entries.length,
        avg_hours: g.entries.length ? +(total / g.entries.length).toFixed(2) : 0,
      };
    });
    summaries.sort((a, b) => b.total_hours - a.total_hours);
    return summaries;
  }
  function computeDaily(entries) {
    if (!entries.length) return [];
    const byDate = {};
    for (const e of entries) byDate[e.date] = (byDate[e.date] || 0) + e.hours;
    const dates = Object.keys(byDate).sort();
    const start = new Date(dates[0] + 'T00:00:00');
    const end = new Date(dates[dates.length - 1] + 'T00:00:00');
    const result = [];
    for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) {
      const key = d.toISOString().slice(0, 10);
      result.push({ date: key, hours: +((byDate[key] || 0)).toFixed(2) });
    }
    return result;
  }

  // ----- Chart -----
  let currentChart = null;
  function renderChart(daily) {
    const isDark = document.documentElement.dataset.theme === 'dark';
    const accent = isDark ? '#60a5fa' : '#3b82f6';
    const textColor = isDark ? '#94a3b8' : '#5f6b7a';
    const gridColor = isDark ? 'rgba(148, 163, 184, 0.12)' : 'rgba(15, 23, 42, 0.06)';

    const canvas = document.getElementById('dailyChart');
    const ctx = canvas.getContext('2d');
    const gradient = ctx.createLinearGradient(0, 0, 0, 260);
    gradient.addColorStop(0, isDark ? 'rgba(96, 165, 250, 0.45)' : 'rgba(59, 130, 246, 0.35)');
    gradient.addColorStop(1, isDark ? 'rgba(96, 165, 250, 0)' : 'rgba(59, 130, 246, 0)');

    if (currentChart) currentChart.destroy();
    currentChart = new Chart(canvas, {
      type: 'line',
      data: {
        labels: daily.map(d => d.date),
        datasets: [{
          label: 'Total hours',
          data: daily.map(d => d.hours),
          borderColor: accent,
          backgroundColor: gradient,
          borderWidth: 2,
          fill: true,
          tension: 0.35,
          pointRadius: 4,
          pointHoverRadius: 6,
          pointBackgroundColor: accent,
          pointBorderColor: isDark ? '#0b1220' : '#ffffff',
          pointBorderWidth: 2,
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        animation: { duration: 400, easing: 'easeOutQuart' },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: isDark ? '#1e293b' : '#1f2933',
            padding: 10, cornerRadius: 6, displayColors: false,
            callbacks: { label: (c) => c.parsed.y.toFixed(2) + ' hours' },
          },
        },
        scales: {
          y: { beginAtZero: true, ticks: { color: textColor, precision: 0 }, grid: { color: gridColor, drawBorder: false } },
          x: { ticks: { color: textColor }, grid: { display: false } },
        },
      }
    });
  }

  // ----- KPI cards -----
  function renderKpis(summaries, daily) {
    const grandTotal = summaries.reduce((s, r) => s + r.total_hours, 0);
    const totalEntries = summaries.reduce((s, r) => s + r.days_worked, 0);
    const avg = summaries.length ? grandTotal / summaries.length : 0;
    const busiest = daily.length ? daily.reduce((a, b) => b.hours > a.hours ? b : a) : { date: '—', hours: 0 };
    const top = summaries[0];

    document.getElementById('kpiTotal').textContent = grandTotal.toFixed(2);
    document.getElementById('kpiTotalSub').textContent = `across ${summaries.length} employee(s)`;
    document.getElementById('kpiAvg').textContent = avg.toFixed(2);
    document.getElementById('kpiAvgSub').textContent = `${totalEntries} entries logged`;
    document.getElementById('kpiBusiest').textContent = busiest.hours.toFixed(2);
    document.getElementById('kpiBusiestSub').textContent = busiest.date || '—';
    document.getElementById('kpiTop').textContent = top ? top.name : '—';
    document.getElementById('kpiTopSub').textContent = top ? `${top.total_hours.toFixed(2)} h` : '0 h';
  }

  // ----- Employee list -----
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  function renderEmployees(summaries) {
    const wrap = document.getElementById('employeeList');
    if (!summaries.length) {
      wrap.innerHTML = '<p style="color:var(--muted);font-size:0.9rem;margin:0;">No entries in this date range.</p>';
      return;
    }
    wrap.innerHTML = summaries.map((s, i) => `
      <details class="employee"${i === 0 ? ' open' : ''} data-employee-id="${escapeHtml(s.id)}">
        <summary>
          <div><span class="name">${escapeHtml(s.name)}</span><span class="id">#${escapeHtml(s.id)}</span></div>
          <div class="stats">
            <strong>${s.total_hours.toFixed(2)} h</strong> &middot;
            ${s.days_worked} day(s) &middot;
            avg ${s.avg_hours.toFixed(2)} h/day
          </div>
        </summary>
        <table>
          <thead><tr>
            <th class="sortable" data-key="date">Date</th>
            <th class="sortable" data-key="clock_in">In</th>
            <th class="sortable" data-key="clock_out">Out</th>
            <th class="sortable hours" data-key="hours">Hours</th>
          </tr></thead>
          <tbody>
            ${s.entries.map(e => `
              <tr>
                <td>${escapeHtml(e.date)}</td>
                <td>${escapeHtml(e.clock_in)}</td>
                <td>${escapeHtml(e.clock_out)}</td>
                <td class="hours">${e.hours.toFixed(2)}</td>
              </tr>`).join('')}
          </tbody>
        </table>
      </details>
    `).join('');
  }

  // ----- Master render -----
  function render(entries) {
    const summaries = computeSummaries(entries);
    const daily = computeDaily(entries);
    renderKpis(summaries, daily);
    renderChart(daily);
    renderEmployees(summaries);
    updateRangeMeta();
  }
  function updateRangeMeta() {
    const meta = document.getElementById('rangeMeta');
    if (!meta) return;
    const from = document.getElementById('dateFrom').value;
    const to = document.getElementById('dateTo').value;
    meta.textContent = `${from} → ${to}`;
  }

  // ----- Date range filter -----
  ['dateFrom', 'dateTo'].forEach(id => {
    document.getElementById(id).addEventListener('input', () => render(filterEntries()));
  });
  document.getElementById('resetRange').addEventListener('click', () => {
    document.getElementById('dateFrom').value = MIN_DATE;
    document.getElementById('dateTo').value = MAX_DATE;
    render(filterEntries());
  });

  // ----- Sortable columns (delegated) -----
  document.addEventListener('click', (ev) => {
    const th = ev.target.closest('th.sortable');
    if (!th) return;
    const table = th.closest('table');
    const tbody = table.querySelector('tbody');
    const key = th.dataset.key;
    const headers = [...table.querySelectorAll('th.sortable')];
    const currentDir = th.dataset.sort;
    const dir = currentDir === 'asc' ? 'desc' : 'asc';
    headers.forEach(h => h.removeAttribute('data-sort'));
    th.dataset.sort = dir;

    const rows = [...tbody.querySelectorAll('tr')];
    const colIdx = headers.indexOf(th);
    const numeric = key === 'hours';
    rows.sort((a, b) => {
      const av = a.children[colIdx].textContent.trim();
      const bv = b.children[colIdx].textContent.trim();
      const cmp = numeric ? parseFloat(av) - parseFloat(bv) : av.localeCompare(bv);
      return dir === 'asc' ? cmp : -cmp;
    });
    rows.forEach(r => tbody.appendChild(r));
  });

  // ----- Initial render -----
  // Python renders the static initial view, so we only invoke the chart once.
  // The KPI/employee blocks already match the unfiltered state.
  renderChart(computeDaily(ALL_ENTRIES));
</script>
</body>
</html>
""")


def render_report(
    summaries: list[dict],
    daily: list[dict],
    output_path: str | os.PathLike[str],
) -> None:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    grand_total = sum(s["total_hours"] for s in summaries)
    total_entries = sum(s["days_worked"] for s in summaries)
    avg_per_employee = grand_total / len(summaries) if summaries else 0.0
    busiest = max(daily, key=lambda d: d["hours"]) if daily else {"date": "", "hours": 0.0}
    date_range = f"{daily[0]['date']} → {daily[-1]['date']}" if daily else ""
    min_date = daily[0]["date"] if daily else ""
    max_date = daily[-1]["date"] if daily else ""

    # Flatten summaries into per-punch entries for client-side filtering.
    all_entries = [
        {
            "employee_id": s["employee_id"],
            "name": s["name"],
            "date": e["date"],
            "clock_in": e["clock_in"],
            "clock_out": e["clock_out"],
            "hours": e["hours"],
        }
        for s in summaries
        for e in s["entries"]
    ]

    html = REPORT_TEMPLATE.render(
        summaries=summaries,
        all_entries=all_entries,
        daily_dates=[d["date"] for d in daily],
        daily_hours=[d["hours"] for d in daily],
        grand_total=grand_total,
        total_entries=total_entries,
        avg_per_employee=avg_per_employee,
        busiest=busiest,
        date_range=date_range,
        min_date=min_date,
        max_date=max_date,
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
    )
    out.write_text(html, encoding="utf-8")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="time_reporter",
        description=(
            "Generate a weekly HTML time-tracking dashboard. "
            "Reads from a CSV (default) or the Practice 1 Google Sheet "
            "(via --time-log-sheet-id)."
        ),
    )
    parser.add_argument(
        "--time-log",
        default=os.environ.get("TIME_LOG_CSV", DEFAULT_TIME_LOG_CSV),
        help=f"Path to time log CSV (default: {DEFAULT_TIME_LOG_CSV} or $TIME_LOG_CSV).",
    )
    parser.add_argument(
        "--time-log-sheet-id",
        default=os.environ.get("TIME_LOG_SHEET_ID"),
        help=(
            "Google Sheet ID for the Practice 1 time log (overrides --time-log). "
            "Defaults to $TIME_LOG_SHEET_ID."
        ),
    )
    parser.add_argument(
        "--time-log-sheet-gid",
        type=int,
        default=int(os.environ["TIME_LOG_SHEET_GID"])
        if os.environ.get("TIME_LOG_SHEET_GID")
        else None,
        help=(
            "Worksheet gid within the time log sheet (from the URL after `#gid=`). "
            "Defaults to $TIME_LOG_SHEET_GID, or the first worksheet."
        ),
    )
    parser.add_argument(
        "--employees",
        default=os.environ.get("EMPLOYEES_CSV", DEFAULT_EMPLOYEES_CSV),
        help=f"Path to employees CSV (default: {DEFAULT_EMPLOYEES_CSV} or $EMPLOYEES_CSV).",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=os.environ.get("REPORT_HTML_OUTPUT", DEFAULT_HTML),
        help=f"HTML output path (default: {DEFAULT_HTML} or $REPORT_HTML_OUTPUT).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug-level logging.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Pick up TIME_LOG_SHEET_ID etc. before the parser reads its defaults.
    from dotenv import load_dotenv

    load_dotenv()

    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    log.debug("loading employees from %s", args.employees)
    try:
        employees = load_csv(args.employees)
    except FileNotFoundError as exc:
        print(f"error: input CSV not found: {exc.filename}", file=sys.stderr)
        return EXIT_BAD_INPUT

    skipped_sheet_rows = 0
    source_label: str
    if args.time_log_sheet_id:
        try:
            from src.sheets_client import SheetsAuthError, SheetsClient, SheetsClientError
        except ImportError as exc:
            print(f"error: Google Sheets deps not installed: {exc}", file=sys.stderr)
            return EXIT_ERROR

        source_label = (
            f"sheet {args.time_log_sheet_id} (gid={args.time_log_sheet_gid})"
        )
        log.debug("loading time log from %s", source_label)
        try:
            client = SheetsClient()
            time_log, skipped_sheet_rows = load_time_log_sheet(
                client, args.time_log_sheet_id, args.time_log_sheet_gid, employees
            )
        except SheetsAuthError as exc:
            print(f"error: Google Sheets auth failed: {exc}", file=sys.stderr)
            return EXIT_BAD_INPUT
        except SheetsClientError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_BAD_INPUT
    else:
        source_label = args.time_log
        log.debug("loading time log from %s", source_label)
        try:
            time_log = load_csv(args.time_log)
        except FileNotFoundError as exc:
            print(f"error: input CSV not found: {exc.filename}", file=sys.stderr)
            return EXIT_BAD_INPUT
        try:
            time_log, skipped_sheet_rows = price_rows(time_log)
        except (KeyError, ValueError) as exc:
            print(f"error: unreadable time log row: {exc}", file=sys.stderr)
            return EXIT_BAD_INPUT

    if not time_log:
        skip_note = (
            f" ({skipped_sheet_rows} row(s) left out: still open, or no total to count)"
            if skipped_sheet_rows
            else ""
        )
        print(
            f"error: no complete entries found in {source_label}{skip_note}",
            file=sys.stderr,
        )
        return EXIT_BAD_INPUT

    try:
        summaries = summarize(time_log, employees)
        daily = daily_totals(time_log)
        render_report(summaries, daily, args.output)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR

    total_entries = sum(s["days_worked"] for s in summaries)
    skip_note = (
        f" ({skipped_sheet_rows} row(s) left out: still open, or no total to count)"
        if skipped_sheet_rows
        else ""
    )
    print(
        f"Wrote report for {len(summaries)} employee(s), "
        f"{total_entries} entries{skip_note} -> {args.output}"
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
