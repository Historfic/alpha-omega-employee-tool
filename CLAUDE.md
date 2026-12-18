# CLAUDE.md

Guidance for Claude Code (claude.ai/code) working in this repository.

## Commands

```bash
venv/Scripts/python.exe -m pytest        # the whole suite (Windows)
python -m pytest                         # elsewhere

python main.py qr           [--csv PATH] [-o OUT] [-v]
python main.py report       [--time-log PATH] [--employees PATH] [-o OUT]
python main.py fill-hours   [--overwrite] [--max-writes N] [--apply] [-v]
```

`fill-hours` is a **dry run unless `--apply` is passed**. It edits a payroll
record, so it prints every cell it would change and writes nothing by default.

## Architecture

Three parts over one Google Sheet. The sheet is the source of truth.

```
QR scan → n8n webhook → Google Sheet ← alpha-omega-dashboard-v2 (read-only)
                             ↑
                        this repo (fill-hours, read-write)
```

This repo holds the QR generator, an HTML reporter, and the `fill-hours`
write-back. The dashboard lives in the sibling repo `alpha-omega-dashboard-v2`
and authenticates read-only — most of the shared rules are documented in its
`CLAUDE.md`.

The clock workflow itself is **not in any repo**. It is an n8n workflow named
`A&O Clock Log`, edited live through the n8n public API. A redacted export and
its documentation are in `docs/n8n/`; that copy is for reading, n8n is the
source of truth. The same goes for `A&O Roster`, which the dashboard's
Employees page posts to and which writes the `Employees` tab — its shared
secret is `ROSTER_TOKEN` in `.env`, and `N8N_ROSTER_WORKFLOW_ID` names it.

Everybody clocks in by PIN (`?pin=`, column D of `Employees`); a QR code only
opens the clock. The per-person cards `qr` prints still lead there, but the
`employee_id` they carry is ignored and the clock asks for a PIN. PINs may
start with 0: they are written as text, and every reader pads a short value
back to four digits because Sheets keeps a typed 0482 as 482.

The dashboard's Clock app (`/clock`) is the other way in: a phone linked once
by PIN punches by `employee_id`, which the clock trusts only with the
`CLOCK_TOKEN` header. See `docs/n8n/README.md`, *The Clock app*.

### The sheet

```
Sheet1      A Date | B Employee | C Time_in | D Time_out | E Total_hours
Employees   A employee_id | B name | C daily_target_hours | D pin | E active
            | F phone | G phone_linked      (the Clock app's phone links)
```

`Sheet1` joins to `Employees` **by name**, so nobody is deleted from the
roster — removing a row orphans every shift filed under that name. Leavers get
`active` = `FALSE`. A blank `active` cell means active.

## Rules the code depends on

**The pay rule exists in three places** — `payable_hours` here,
`computeTotalHours` in the workflow's `Decide` node, and `expectedShiftHours`
in the dashboard. Change one and you must change all three. This copy was left
behind once: it went on deducting a one-hour break long after the other two
stopped, and would have written figures the dashboard immediately flags as
wrong.

**All three are held to `tests/fixtures/pay-rule.cases.json`.** The file is
identical in this repo and the dashboard's; `tests/test_pay_rule.py` checks
`payable_hours` and `fill-hours` against every case and fails if the
dashboard's copy differs (it skips that check when the sibling repo isn't
checked out, as in CI). The dashboard's suite runs the export's actual `Decide`
code against the same cases. To change the rule: edit the cases in both files,
then make all three pass.

The rule: **every clocked hour, rounded to the hour, rounding up from 40
minutes past — and no total past twelve hours.** No fixed shift length. Hours
are flexible against a five-hour target, so clocking in early and out early is
a normal day. Past `MAX_SHIFT_HOURS` (12, `STALE_SHIFT_HOURS` in `Decide`) a
row is a forgotten clock-out: the clock leaves the total blank and this
command must too. It was 16 here once, which would have written a 14-hour
total straight back into a cell the clock had refused to fill. In and out in
the same minute is 0 hours, not 24.

**A bare `10:00` is 24-hour time**, not an evening clock-out. `parse_time_of_day`
reads it as 10 AM; against a 6 PM clock-in that is sixteen hours, past the
cap, so `None` rather than a guess. (Under the old 16-hour cap that exact case
paid 16.) This is the trap behind the original double-billing bug.

**A shift crossing midnight reads as a negative span**, because both clock
times carry the same sheet date. Add a day, capped at `MAX_SHIFT_HOURS` —
beyond that it is bad data, not a long shift.

**`report` counts what the sheet counts.** From the sheet, a row's hours are its
`Total_hours`, exactly as the dashboard totals them; a blank total is left out
and counted, never derived. From a CSV, which has no total, `payable_hours` is
applied. It once summed the raw clock span — a fourth rule, with overnight
shifts as negative hours — and crashed on the live sheet's `6:12:00 PM`.

**A spacer row still consumes its sheet row number.** `build_plan` counts rows
positionally; skipping a blank one would land every write below it a row off.

## What `fill-hours` must never do

The tests are weighted toward the refusals, and they are the point of the
command:

- **Never write without `--apply`.** Dry run is the default.
- **Never touch an open shift.** No `Time_out` means there is nothing to total.
- **Never overwrite a typed figure** unless `--overwrite` is passed. A number
  someone entered is a human decision and outranks anything computed.
- **Never guess** at unreadable clock times, or spans past twelve hours —
  report and skip. Every row it skips that the dashboard flags is listed, so
  the two name the same rows.
- **Never exceed `--max-writes`** (default 200), so a misconfigured run cannot
  rewrite the sheet.

Writes go out as one batched request rather than a call per cell: a hundred
individual writes would burn the per-minute quota and could leave the sheet
half-updated.

## Writing code here

Comments explain **why**, usually by naming the failure the code prevents.
Tests carry the same weight — `tests/` records policy decisions, so when
behaviour changes, update the reasoning rather than just the assertion.
