# The clock-in / clock-out workflow

The thing that actually records a shift does not live in this repo, or in the
dashboard repo. It is an **n8n workflow named `clock-in-out`**, and for a long
time it was invisible: the QR codes this tool prints encode a bare
`employee_id`, so nothing in the code says what reads them.

A sanitized export lives here so the logic is version-controlled and readable
without n8n access. It is a copy for reference — **n8n remains the source of
truth**, and editing this file changes nothing.

> The Clock app's changes (below) were applied to both live workflows on
> 2026-12-18 with `clock_app_patch.py`, after the `Employees` F:G headers and
> the `Clock_Audit` tab were added. A re-export then matched these files in
> every node and every line of code.

## How a scan becomes a row

```
QR scan
   │
   ▼
Webhook  ──▶  Edit Fields  ──▶  If (valid id + action?)
                                   │            │
                                   │            └──▶  Respond Error
                                   ▼
                            Read All Rows  ──▶  Decide  ──▶  Switch
                                                                │
                        ┌───────────────────────────────────────┤
                        ▼                                       ▼
                   Append row                              Update row
                   (clock IN)                              (clock OUT)
                        │                                       │
                        └──────────────┬────────────────────────┘
                                       ▼
                         Read Pivot Layout ─▶ Build Pivot Cells ─▶ Write Pivot
```

`Decide` is the brain. It matches the employee, finds any open shift, works out
the hours, and builds the HTML the worker sees on their phone.

## How hours are counted

`computeTotalHours` in `Decide` pays every hour on the clock, against a
five-hour target that is advice, not a cap:

| Condition | `Total_hours` |
|---|---|
| Up to 12 hours on the clock | clock-out minus clock-in, rounded to the hour — up from 40 min past (4h39m → 4, 4h40m → 5) |
| Under 40 minutes in all, or a double tap | **0** — a figure, not a blank |
| Clocked out after midnight | counted straight through; no cliff |
| Open more than 12 hours (`STALE_SHIFT_HOURS`) | **blank** — a forgotten clock-out. The row still closes, so the next scan isn't locked out, and the dashboard flags it for a person to settle |

Hours are counted **to the minute**, because the minute is all the sheet keeps:
`Decide` takes `now` with `startOf('minute')`, so the total is worked out from
exactly the `Time_out` it writes. It used the seconds until December 2026, and
a clock-out at 4h39m45s paid 5 against a row that reads 4h39m — the dashboard
then flagged the clock's own figure as wrong.

(An older version of this table described a fixed five-hour shift. That rule
is gone; rows written under it still read 5 against longer clock spans, and
the dashboard lists them as rows the rule can't explain.)

This rule has two other copies — `expectedShiftHours` in the dashboard and
`payable_hours` in this repo's `fill-hours` — and all three are held to one
table of cases, `tests/fixtures/pay-rule.cases.json`, in both repos. The
dashboard's suite executes this export's `Decide` code against those cases, so
**re-export after any change to `Decide`**: a stale copy here tests the wrong
code.

## Emergency hours are gone

The workflow used to classify any shift starting outside 4–11 PM as an
emergency, leave `Total_hours` blank, and write the hours to an
`Emergency_Log` column instead. When that column was deleted from the sheet,
the branch kept firing — and because the Google Sheets node silently drops
unknown columns, it did not error. It recorded a worked shift as no hours at
all before anyone noticed.

Every emergency feature has been removed: the classification, the blank-total
branch, the column mappings on both Sheets nodes, and the pivot column. Every
shift now totals the same way, so no path can leave hours unrecorded.

## Clocking in with a PIN

Everybody identifies with their PIN; a QR code only opens the clock. One
shared code serves everyone — it is on the dashboard's Employees page, with a
printable sheet at `/employees/qr`, both behind the page's password since the
code is the bare webhook link:

| Request | What happens |
|---|---|
| no `pin` | `Decide` returns `ask_pin` → **Respond Ask PIN**, a form that resubmits as `?pin=NNNN` |
| `?pin=NNNN` | the person whose `Employees` column D holds that PIN, then the usual choose page |
| `?employee_id=001` (an old per-person card) | **ignored** — asks for a PIN like the shared code |

The per-person cards used to pick the person by their `employee_id`, which
meant a card left on a desk, or a photo of one, clocked its owner in or out for
whoever scanned it. They still work as a way in; the id they carry no longer
decides anything.

The confirm taps carry the PIN (`display_ident`), so the person is resolved
again on the tap. A PIN shared by two people opens **neither** account,
and a wrong PIN, a leaver's PIN and a shared PIN all get the same "That PIN
did not match" answer, so the page tells a guesser nothing.

PINs may start with 0. Sheets keeps a typed `0482` as the number 482, so the
roster workflow writes PINs as text and `Decide` pads a short stored value back
to four digits. A blank cell never matches.

## The Clock app (app mode)

The dashboard's `/clock` page puts the clock on each person's own phone: link
the phone once with a PIN, then one button. It reaches this same workflow, so
every punch is still checked and written here.

| Request | What happens |
|---|---|
| `via=app`, header `x-clock-token` matching `CLOCK_TOKEN`, `employee_id`, `action` | **app mode**: the person is taken from `employee_id` (compared as a number); any `pin` is ignored; no confirm page — the phone asked already. Answered in JSON by **Respond App** |
| the same with `audit_only=1` | nothing punched: the dashboard refused it (off the office Wi-Fi, a wrong PIN while linking, a phone already linked), and only the audit row is written |
| anything without that token | exactly as before. An `employee_id` still picks nobody, so the old cards gain nothing |

App punches go through their own **Append row (app)** / **Update row (app)**
(same settings as the QR pair) so the answer can be JSON instead of a page;
both feed the same pivot branch. `Decide` makes the dashboard's checks again
against the sheet as it stands: refuses a second clock-in while today's shift
is open, and refuses a clock-out whose open row is from an earlier day and
more than 12 hours old — closing that from a phone left on its clocked-in
screen would end Monday's shift on Friday. (The QR still closes such a row
with a blank total, as it always has.)

**`Clock_Audit`** — a tab with the header row
`Date | Time | Employee | Action | IP | Presence | Enforcing | Note` — gets one
row per app punch or refusal, from **Write Audit** after the answer has gone
back. It has `onError: continueRegularOutput`: a missing tab or a Sheets error
there never touches the punch. It is how the office address in the
dashboard's `CLOCK_ALLOWED_IPS` is checked before `CLOCK_ENFORCE` turns anyone
away.

**`QR_PUNCHES`**, a constant at the top of `Decide`, retires the QR. **It has
been `false` since 2026-12-21**, the owner's decision: a request without the
token gets **Respond QR Retired** ("The clock is on your phone now") and
records nothing, whatever PIN it carries. Left on, the old link would walk
round the office Wi-Fi check, and a PIN anybody can be told would punch for its
owner. The PIN code paths are still in `Decide`, dormant, so setting it back to
`true` restores the QR in one edit.

The roster workflow keeps the phone links, in two new `Employees` columns:
**F `phone`**, the SHA-256 of the phone's secret (never the secret), and
**G `phone_linked`**, the day it was linked, both written as text. Its `Plan`
gains `linkPhone {id, hash}` — refused with a `flag` (`not-found`, `inactive`,
`already-linked`, `invalid`) that the dashboard reads, checked against the
sheet at write time so two phones racing for one person can't both win — and
`resetPhone {id}`, which clears F:G. `Read Roster` now reads A:G; `add` still
writes A:E only.

### Applying the Clock app changes

Done on 2026-12-18; kept as the record of how, and for a rebuild.


1. In the sheet: add headers **F `phone`** and **G `phone_linked`** to
   `Employees`, and a tab **`Clock_Audit`** with the eight headers above.
2. Fetch both live workflows, run `patch_clock` and `patch_roster` from
   `clock_app_patch.py` on them, put the real token in place of
   `YOUR_CLOCK_TOKEN` in `Decide`, syntax-check the Code nodes, and push.
   New nodes copy their credentials and spreadsheet from the live nodes
   beside them. Each patch refuses a workflow that has changed since it was
   written, rather than half-apply.
3. Set `CLOCK_TOKEN` (the same value) in the dashboard's environment, and
   `CLOCK_ALLOWED_IPS` once the office address is measured. Leave
   `CLOCK_ENFORCE` unset.
4. Link a phone, punch in and out, and check Sheet1, Sheet2 and `Clock_Audit`.
5. Re-export both workflows (redacted), and merge this branch.

## Known limits

- **Four-digit PINs, no lockout.** Nothing slows down somebody trying PINs
  against the webhook, which is one reason its path is redacted below. The PIN
  also travels in the URL, so it lands in the phone's history and in n8n's
  execution log.
- **Whole-sheet read per scan.** `Read All Rows` pulls the entire log on every
  scan. Fine at this size; it will drag as the log grows.

## Managing the roster

The roster is the **`Employees` tab** of the same spreadsheet, and the clock
reads it on every scan:

```
      A            B       C                   D     E
1     employee_id  name    daily_target_hours  pin   active
2     001          Ivan    5                   ••••  TRUE
3     002          Daniel  5                         FALSE
4     003          Jeremy  5                   ••••  TRUE
```

Change it from the dashboard's **Employees** page (password-protected): add
someone, change a name or PIN, deactivate or reactivate. The dashboard reads
the sheet only, so the page posts to a second workflow, **`A&O Roster`**
(`POST /webhook/ao-roster`, refused without the `x-roster-token` header that
matches `ROSTER_TOKEN` in `.env`). It re-reads the tab, checks what only the
sheet can know — is that PIN taken, did somebody take that id a second ago —
and writes. Redacted copy: `roster.workflow.json`.

| To | Do |
|---|---|
| Add someone | Employees page → **Add to the roster**. They can clock in by PIN at once |
| Remove someone | **Deactivate** — their row and shifts stay |
| Rename someone | Edit the name. Every `Sheet1` row and their `Sheet2` pivot headers move with it, in one batched write — the clock matches names exactly, so leaving them would strand an open shift |

**Ids are never reused.** A new person gets one past the highest id ever
issued. The clock no longer goes by id, but an id still names one person on
old cards, in notes and in history.

## The `Sheet2` pivot

One row per date, and per person an In/Out pair plus a total. No names are
listed in the workflow: `Read Pivot Layout` reads column A and header rows 1–2
in one `batchGet`, and `Build Pivot Cells` finds each person's columns by
header — their name over the In/Out pair in row 1 (merged across both), and
`Total Hours of <name>` in row 2.

```
row 1         | Ivan    | Daniel  | Nae     |                         …  | Jeremy  |
row 2   Date  | In  Out | In  Out | In  Out | Total Hours of Ivan …   …  | In  Out | Total Hours of Jeremy
```

A name list in that node once left everybody added after it out of the pivot.
Now somebody with no columns gets a block on their first scan, **appended past
the last used column** with the same header formatting. Appending rather than
inserting beside the others is deliberate: nothing existing moves, so no
historical cell and no hand-written formula in the tab (there are weekly
`=SUM(...)` cells) ever shifts. Renaming somebody on the Employees page renames
their pivot headers in the same batched write, so their history stays theirs.

If the header rows cannot be read — or row 2 no longer starts with `Date` — the
node writes nothing rather than guess at columns. The punch itself is never at
risk: this branch runs after the scan has been recorded and answered.

**Deactivate leavers, never delete them.** `Time_Log` joins to the roster by
**name**, so removing a row orphans every shift ever filed under it. `FALSE`
takes someone off the clock while their history stays readable.

**A blank `active` cell means active.** Only an explicit `false`, `no`, `n`,
`0`, `inactive` or `left` deactivates. Reading a missing column as "not
active" would take the whole team off the clock at once.

An id that is absent or deactivated is refused outright — the scan returns
"not on the roster" and writes nothing. That matters: it used to write
`Unknown (003)` into the payroll sheet, which looks like a real shift and
gets paid.

## What is redacted

Placeholders replace anything that grants access or names a live resource:

| Placeholder | What it was |
|---|---|
| `YOUR_WEBHOOK_PATH`, `YOUR_WEBHOOK_ID` | the live clock-in endpoint |
| `YOUR_SPREADSHEET_ID` | the time log spreadsheet |
| `YOUR_CREDENTIAL_ID`, `YOUR_CREDENTIAL_NAME` | n8n Google credential refs |
| `YOUR_ROSTER_TOKEN` | the roster webhook's shared secret (`ROSTER_TOKEN`) |
| `YOUR_CLOCK_TOKEN` | the clock's app-mode secret (`CLOCK_TOKEN`), in `Decide` |

Importing this file will not work until those are filled in. That is deliberate
— this repo is public, and the webhook path is enough on its own to write to
your payroll sheet.

## Re-exporting after a change

In n8n: open the workflow → **⋯** → **Download**. Or through the public API:

```bash
curl -H "X-N8N-API-KEY: $N8N_API_KEY" \
  "$N8N_BASE_URL/api/v1/workflows/$N8N_WORKFLOW_ID"
```

Both variables are in `.env.example`. Redact the values above before
committing the result.
