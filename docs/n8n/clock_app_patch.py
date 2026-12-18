"""The Clock app's changes to the two n8n workflows, as one repeatable edit.

    python docs/n8n/clock_app_patch.py            # rewrite the two exports here

The same functions take the live workflows, fetched from the n8n API, when the
change is applied for real: new nodes copy their credentials and spreadsheet
from the nodes already beside them, so nothing secret is written in this file.
The clock token is the one exception; it goes in as YOUR_CLOCK_TOKEN here and
is swapped for the real value only in the copy pushed to n8n.

Each edit finds the exact text it replaces and fails if it is missing or
already changed, so a workflow edited since this was written is refused, not
half-patched. Design: alpha-omega-dashboard-v2/docs/superpowers/specs/
2026-12-18-clock-app-design.md.
"""

from __future__ import annotations

import copy
import json
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOKEN_PLACEHOLDER = "YOUR_CLOCK_TOKEN"


def _swap(text: str, old: str, new: str, what: str) -> str:
    if text.count(old) != 1:
        raise SystemExit(f"{what}: expected the text once, found it {text.count(old)} times")
    return text.replace(old, new)


def _node(workflow: dict, name: str) -> dict:
    for node in workflow["nodes"]:
        if node["name"] == name:
            return node
    raise SystemExit(f"no node named {name!r}")


def _new_id() -> str:
    return str(uuid.uuid4())


# --------------------------------------------------------------------- clock

DECIDE_TOP_OLD = """const ef = $('Edit Fields').first().json;
const pin = String(ef.pin ?? '').trim();
const action = String(ef.action || '').toLowerCase();
const confirmed = String(ef.confirm || '') === '1';
const allRows = $input.all().map(i => i.json);

// Everybody identifies with their PIN; a QR code only opens the clock. The
// per-person codes already printed still lead here, but the employee_id they
// carry no longer picks anybody -- a card left on a desk, or a photo of one,
// would otherwise clock its owner in or out for whoever scanned it. Any scan
// without a PIN, old card or shared code, asks for one.
if (!pin) {
  return [{ json: { operation: 'ask_pin' } }];
}

// The roster comes from the Employees tab"""

DECIDE_TOP_NEW = """const ef = $('Edit Fields').first().json;
const pin = String(ef.pin ?? '').trim();
const action = String(ef.action || '').toLowerCase();
const confirmed = String(ef.confirm || '') === '1';
const allRows = $input.all().map(i => i.json);

// To the minute, because that is all the sheet keeps: Time_out is written as
// h:mm, and the dashboard and fill-hours total from that minute. Counting the
// seconds as well turned 4h39m45s into 4h40m -- an hour paid that the row
// itself shows was not worked -- and the dashboard flagged the clock's own
// figure as wrong. Same at the 12-hour line: 720m45s read as stale.
const now = DateTime.now().setZone('Asia/Manila').startOf('minute');
const dateStr = now.toFormat('MM/dd/yyyy');
const timeStr = now.toFormat('h:mm a');

// ---------------------------------------------------------------- app mode
// The Clock app (the dashboard's /clock page) punches for a phone it has
// already linked to one person, so it names that person by employee_id. Only
// a request carrying the clock token may: the printed cards carry an
// employee_id as well, and from them it must still pick nobody.
const CLOCK_TOKEN = '__CLOCK_TOKEN__';
const hook = $('Webhook').first().json;
const q = hook.query || {};
const viaApp = String(q.via || '') === 'app'
  && CLOCK_TOKEN !== ''
  && String((hook.headers || {})['x-clock-token'] || '') === CLOCK_TOKEN;

// Turned off once everybody has linked a phone. A scan then records nothing
// and points at the app: left on, the old link would walk round the office
// Wi-Fi check the app makes.
const QR_PUNCHES = true;
if (!viaApp && !QR_PUNCHES) {
  return [{ json: { operation: 'qr_retired' } }];
}

// One Clock_Audit row for every app punch or refusal: who, from which
// address, and whether the office check was enforcing. Written after the
// answer has gone back, so it can never slow or block a punch.
function auditRow(what, who, note) {
  return {
    Date: dateStr,
    Time: timeStr,
    Employee: who,
    Action: what,
    IP: String(q.audit_ip || ''),
    Presence: String(q.audit_presence || ''),
    Enforcing: String(q.audit_enforcing || ''),
    Note: note,
  };
}
function appAnswer(body, who, note) {
  return [{ json: { operation: 'app_answer', app_response: body, audit: auditRow(action, who, note) } }];
}

// The roster comes from the Employees tab"""

DECIDE_PERSON_OLD = """const person = findByPin(pin);

// A blank 'active' cell means active. Reading a missing column as "not
// active" would take the whole team off the clock; only an explicit no does.
const INACTIVE = ['false', 'no', 'n', '0', 'inactive', 'left'];
const isActive = person && !INACTIVE.includes(String(person.active ?? '').trim().toLowerCase());

if (!person || !isActive) {
  // Same answer for a wrong PIN, a leaver's and a shared one, so the page
  // tells somebody guessing nothing about which they hit.
  return [{ json: { operation: 'unknown_employee', display_employee: '', display_via_pin: true } }];
}"""

DECIDE_PERSON_NEW = """// Ids are compared as numbers, as the roster workflow compares them: '3',
// '003' and a cell Sheets has turned into the number 3 are one person.
function idNum(v) {
  const m = /^0*(\\d+)$/.exec(String(v ?? '').trim());
  return m ? Number(m[1]) : null;
}
function findById(id) {
  const n = idNum(id);
  if (n === null) return null;
  const owners = roster.filter((r) => idNum(r.employee_id) === n);
  return owners.length === 1 ? owners[0] : null;
}
const nameOf = (r) => (r ? String(r.name || '').trim() : '');

// A refusal the dashboard decided itself (off the office network, a wrong
// PIN while linking, a phone already linked). Nothing to punch; only the
// audit row is written.
if (viaApp && String(q.audit_only || '') === '1') {
  return [{ json: {
    operation: 'app_answer',
    app_response: { ok: true },
    audit: auditRow(String(q.audit_action || ''), nameOf(findById(q.employee_id)), String(q.audit_note || '')),
  } }];
}

// Everybody identifies with their PIN; a QR code only opens the clock. The
// per-person codes already printed still lead here, but the employee_id they
// carry no longer picks anybody -- a card left on a desk, or a photo of one,
// would otherwise clock its owner in or out for whoever scanned it. Any scan
// without a PIN, old card or shared code, asks for one.
if (!viaApp && !pin) {
  return [{ json: { operation: 'ask_pin' } }];
}

// From the app a PIN is ignored: the phone's link has already said who this
// is, and a PIN riding along must not be able to name somebody else.
const person = viaApp ? findById(q.employee_id) : findByPin(pin);

// A blank 'active' cell means active. Reading a missing column as "not
// active" would take the whole team off the clock; only an explicit no does.
const INACTIVE = ['false', 'no', 'n', '0', 'inactive', 'left'];
const isActive = person && !INACTIVE.includes(String(person.active ?? '').trim().toLowerCase());

if (!person || !isActive) {
  if (viaApp) {
    return appAnswer(
      { ok: false, reason: 'inactive', message: "You're not on the active roster. Talk to the admin." },
      nameOf(person),
      'refused: not on the active roster',
    );
  }
  // Same answer for a wrong PIN, a leaver's and a shared one, so the page
  // tells somebody guessing nothing about which they hit.
  return [{ json: { operation: 'unknown_employee', display_employee: '', display_via_pin: true } }];
}"""

DECIDE_NOW_OLD = """// To the minute, because that is all the sheet keeps: Time_out is written as
// h:mm, and the dashboard and fill-hours total from that minute. Counting the
// seconds as well turned 4h39m45s into 4h40m -- an hour paid that the row
// itself shows was not worked -- and the dashboard flagged the clock's own
// figure as wrong. Same at the 12-hour line: 720m45s read as stale.
const now = DateTime.now().setZone('Asia/Manila').startOf('minute');
const dateStr = now.toFormat('MM/dd/yyyy');
const timeStr = now.toFormat('h:mm a');

// What a full shift"""

DECIDE_NOW_NEW = """// What a full shift"""

DECIDE_CONFIRM_OLD = "if (!confirmed) {"
DECIDE_CONFIRM_NEW = """// The app asks on the phone, with its own confirm screen, before it sends a
// punch; its request is the tap.
if (!confirmed && !viaApp) {"""

DECIDE_IN_OLD = """  if (openRows.length > 0 && openedToday(openRows[openRows.length - 1].Date)) {
    const openRow = openRows[openRows.length - 1];
    return [{ json: {"""

DECIDE_IN_NEW = """  if (openRows.length > 0 && openedToday(openRows[openRows.length - 1].Date)) {
    const openRow = openRows[openRows.length - 1];
    if (viaApp) {
      return appAnswer(
        { ok: false, reason: 'already-in', message: "You're already clocked in." },
        employeeName,
        'refused: already clocked in',
      );
    }
    return [{ json: {"""

DECIDE_APPEND_OLD = """  return [{ json: {
    operation: 'append',
    Date: dateStr,"""

DECIDE_APPEND_NEW = """  return [{ json: {
    operation: viaApp ? 'append_app' : 'append',
    ...(viaApp ? {
      app_response: { ok: true, action: 'in', name: employeeName, timeIn: timeStr, verse: v.text + ' (' + v.ref + ')' },
      audit: auditRow('in', employeeName, 'clocked in'),
    } : {}),
    Date: dateStr,"""

DECIDE_OUT_OLD = """  const open = findOpenRows();
  if (open.length === 0) {
    return [{ json: { operation: 'no_clock_in', display_employee: employeeName } }];
  }
  const row = open[open.length - 1];
  const inDt = parseInDt(row.Date, row.Time_in);
  if (!inDt) {
    return [{ json: { operation: 'no_clock_in', display_employee: employeeName } }];
  }"""

DECIDE_OUT_NEW = """  const open = findOpenRows();
  const notIn = () => appAnswer(
    { ok: false, reason: 'not-in', message: "You're not clocked in." },
    employeeName,
    'refused: not clocked in',
  );
  if (open.length === 0) {
    if (viaApp) return notIn();
    return [{ json: { operation: 'no_clock_in', display_employee: employeeName } }];
  }
  const row = open[open.length - 1];
  const inDt = parseInDt(row.Date, row.Time_in);
  if (!inDt) {
    if (viaApp) return notIn();
    return [{ json: { operation: 'no_clock_in', display_employee: employeeName } }];
  }
  // The app counts a row as the shift in progress only while it was opened
  // today or under STALE_SHIFT_HOURS ago -- the dashboard's own test, made
  // again here against the sheet as it is now. An older open row is a
  // forgotten clock-out: closing it from a phone left on the clocked-in
  // screen would end Monday's shift on Friday.
  if (viaApp && !openedToday(row.Date)
      && Math.round(now.diff(inDt, 'minutes').minutes) > STALE_SHIFT_HOURS * 60) {
    return notIn();
  }"""

DECIDE_UPDATE_OLD = """  return [{ json: {
    operation: 'update',
    row_number: row.row_number,"""

DECIDE_UPDATE_NEW = """  return [{ json: {
    operation: viaApp ? 'update_app' : 'update',
    ...(viaApp ? {
      app_response: {
        ok: true, action: 'out', name: employeeName, timeIn: row.Time_in, timeOut: timeStr,
        total: stale ? null : totalHours, verse: v.text + ' (' + v.ref + ')',
      },
      audit: auditRow('out', employeeName, stale ? 'clocked out; over 12 hours, no total' : 'clocked out'),
    } : {}),
    row_number: row.row_number,"""

DECIDE_END_OLD = """return [{ json: { operation: 'no_clock_in', display_employee: 'Unknown' } }];"""
DECIDE_END_NEW = """if (viaApp) {
  return appAnswer({ ok: false, reason: 'error', message: 'Clock in or clock out?' }, employeeName, 'refused: no action');
}
return [{ json: { operation: 'no_clock_in', display_employee: 'Unknown' } }];"""

PIVOT_OLD = """    if (j.operation === 'append') {
      if (has(j.Time_in)) requests.push(cell(rowIndex, cols.in, j.Time_in, 'string'));
    } else if (j.operation === 'update') {"""
PIVOT_NEW = """    // The Clock app's punches are the same writes, routed apart only so its
    // answer can be JSON.
    const op = String(j.operation || '').replace(/_app$/, '');
    if (op === 'append') {
      if (has(j.Time_in)) requests.push(cell(rowIndex, cols.in, j.Time_in, 'string'));
    } else if (op === 'update') {"""

RETIRED_PAGE = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    '<meta name="theme-color" content="#0f172a"><title>Use the Clock app</title><style>'
    "*{box-sizing:border-box;margin:0;padding:0}body{font-family:-apple-system,BlinkMacSystemFont,"
    '"Segoe UI",Roboto,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;align-items:center;'
    "justify-content:center;min-height:100vh;min-height:100dvh;padding:1rem;line-height:1.5}"
    ".card{background:#1e293b;border:1px solid #334155;border-radius:1.5rem;padding:2.25rem 1.5rem;"
    "width:100%;max-width:30rem;text-align:center}.badge{display:inline-block;padding:.6rem 1.2rem;"
    "border-radius:999px;background:#d97706;color:#fff;font-weight:700;letter-spacing:.12em;"
    "text-transform:uppercase}h1{font-size:1.9rem;font-weight:600;margin:1.5rem 0 .75rem;color:#f1f5f9}"
    ".msg{color:#cbd5e1;font-size:1.05rem}</style></head><body><main class=\"card\">"
    '<span class="badge">Nothing recorded</span><h1>The clock is on your phone now</h1>'
    '<p class="msg">Open the <strong>Alpha &amp; Omega Clock</strong> app on your phone to clock in '
    "or out. This code no longer records shifts. No phone linked yet? Ask the admin.</p>"
    "</main></body></html>"
)


def _switch_rule(key: str) -> dict:
    return {
        "outputKey": key,
        "renameOutput": True,
        "conditions": {
            "options": {"version": 2, "typeValidation": "loose", "leftValue": "", "caseSensitive": True},
            "conditions": [
                {
                    "operator": {"operation": "equals", "type": "string"},
                    "rightValue": key,
                    "id": _new_id(),
                    "leftValue": "={{ $json.operation }}",
                }
            ],
            "combinator": "and",
        },
    }


def patch_clock(workflow: dict) -> dict:
    w = copy.deepcopy(workflow)
    names = {n["name"] for n in w["nodes"]}
    if "Respond App" in names:
        raise SystemExit("clock: the Clock app changes are already in this workflow")

    decide = _node(w, "Decide")["parameters"]
    code = decide["jsCode"]
    for old, new, what in [
        (DECIDE_TOP_OLD, DECIDE_TOP_NEW, "Decide: top"),
        (DECIDE_PERSON_OLD, DECIDE_PERSON_NEW, "Decide: person"),
        (DECIDE_NOW_OLD, DECIDE_NOW_NEW, "Decide: now"),
        (DECIDE_CONFIRM_OLD, DECIDE_CONFIRM_NEW, "Decide: confirm"),
        (DECIDE_IN_OLD, DECIDE_IN_NEW, "Decide: in"),
        (DECIDE_APPEND_OLD, DECIDE_APPEND_NEW, "Decide: append"),
        (DECIDE_OUT_OLD, DECIDE_OUT_NEW, "Decide: out"),
        (DECIDE_UPDATE_OLD, DECIDE_UPDATE_NEW, "Decide: update"),
        (DECIDE_END_OLD, DECIDE_END_NEW, "Decide: end"),
    ]:
        code = _swap(code, old, new, what)
    decide["jsCode"] = code.replace("__CLOCK_TOKEN__", TOKEN_PLACEHOLDER)

    pivot = _node(w, "Build Pivot Cells")["parameters"]
    pivot["jsCode"] = _swap(pivot["jsCode"], PIVOT_OLD, PIVOT_NEW, "Build Pivot Cells")

    rules = _node(w, "Switch")["parameters"]["rules"]["values"]
    if [r["outputKey"] for r in rules] != [
        "append", "update", "no_clock_in", "no_clock_out", "unknown_employee", "choose", "ask_pin",
    ]:
        raise SystemExit("Switch: its outputs are not the ones this patch was written against")
    rules.extend(_switch_rule(k) for k in ("append_app", "update_app", "app_answer", "qr_retired"))

    append = _node(w, "Append row")
    update = _node(w, "Update row")
    append_app = copy.deepcopy(append) | {"id": _new_id(), "name": "Append row (app)", "position": [1440, -700]}
    update_app = copy.deepcopy(update) | {"id": _new_id(), "name": "Update row (app)", "position": [1440, -880]}

    respond_app = {
        "parameters": {
            "respondWith": "json",
            "responseBody": "={{ JSON.stringify($('Decide').first().json.app_response) }}",
            "options": {},
        },
        "id": _new_id(),
        "name": "Respond App",
        "type": "n8n-nodes-base.respondToWebhook",
        "typeVersion": 1.5,
        "position": [1680, -800],
    }

    audit_columns = ["Date", "Time", "Employee", "Action", "IP", "Presence", "Enforcing", "Note"]
    write_audit = {
        "parameters": {
            "operation": "append",
            "documentId": copy.deepcopy(append["parameters"]["documentId"]),
            # By name: the tab is new, and its gid is not known until it exists.
            "sheetName": {"__rl": True, "value": "Clock_Audit", "mode": "name"},
            "columns": {
                "mappingMode": "defineBelow",
                "value": {c: "={{ $('Decide').first().json.audit." + c + " }}" for c in audit_columns},
                "matchingColumns": [],
                "schema": [
                    {
                        "id": c, "displayName": c, "required": False, "defaultMatch": False,
                        "display": True, "type": "string", "canBeUsedToMatch": True,
                    }
                    for c in audit_columns
                ],
                "attemptToConvertTypes": False,
                "convertFieldsToString": True,
            },
            "options": {},
        },
        "id": _new_id(),
        "name": "Write Audit",
        "type": append["type"],
        "typeVersion": append["typeVersion"],
        "position": [1900, -800],
        "credentials": copy.deepcopy(append.get("credentials", {})),
        # The punch is already written and answered; a missing tab or a
        # Sheets hiccup here must not turn it into an error.
        "onError": "continueRegularOutput",
    }

    respond_retired = {
        "parameters": {
            "respondWith": "text",
            "responseBody": RETIRED_PAGE,
            "options": {
                "responseCode": 200,
                "responseHeaders": {"entries": [{"name": "Content-Type", "value": "text/html; charset=utf-8"}]},
            },
        },
        "id": _new_id(),
        "name": "Respond QR Retired",
        "type": "n8n-nodes-base.respondToWebhook",
        "typeVersion": 1.5,
        "position": [1680, -620],
    }

    w["nodes"].extend([append_app, update_app, respond_app, write_audit, respond_retired])

    link = lambda node: {"node": node, "type": "main", "index": 0}  # noqa: E731
    c = w["connections"]
    c["Switch"]["main"].extend(
        [[link("Append row (app)")], [link("Update row (app)")], [link("Respond App")], [link("Respond QR Retired")]]
    )
    c["Append row (app)"] = {"main": [[link("Respond App"), link("Read Pivot Layout")]]}
    c["Update row (app)"] = {"main": [[link("Respond App"), link("Read Pivot Layout")]]}
    c["Respond App"] = {"main": [[link("Write Audit")]]}
    return w


# -------------------------------------------------------------------- roster

PLAN_END_OLD = """return reject('Unknown action "' + action + '".');"""

PLAN_END_NEW = """// ------------------------------------------------------------ phone links
// The Clock app links one phone to one person. Column F holds a hash of the
// phone's secret (never the secret), G the day it was linked. Refusals carry
// a flag the dashboard reads.
const refuse = (flag, message) => [{ json: { op: 'reject', flag, message } }];

if (action === 'linkPhone' || action === 'resetPhone') {
  const id = String(body.id || '').trim();
  let found = -1;
  for (let i = 0; i < data.length; i += 1) {
    if (sameId(data[i][0], id)) { found = i; break; }
  }
  if (found === -1) return refuse('not-found', id + ' is not on the roster.');
  const row = data[found];
  const who = String(row[1] || id).trim();
  const cells = base + range('F' + (found + 2) + ':G' + (found + 2));
  const linked = String(row[5] || '').trim() !== '';

  if (action === 'linkPhone') {
    const hash = String(body.hash || '').trim().toLowerCase();
    if (!/^[0-9a-f]{64}$/.test(hash)) return refuse('invalid', 'That phone link is malformed.');
    if (inactive(row[4])) return refuse('inactive', who + ' is not on the active roster.');
    // Checked here, against the sheet at the moment of writing: two phones
    // racing to link the same person both pass the dashboard's read.
    if (linked) return refuse('already-linked', who + ' already has a phone linked.');
    const today = DateTime.now().setZone('Asia/Manila').toFormat('yyyy-MM-dd');
    return [{ json: {
      op: 'set',
      url: cells,
      // Apostrophes keep both as text: a hash that happens to read as a
      // number, or a date Sheets reformats, would no longer match.
      values: [["'" + hash, "'" + today]],
      message: 'This phone is now ' + who + "'s.",
    } }];
  }

  if (!linked) return refuse('not-linked', who + ' has no phone linked.');
  return [{ json: {
    op: 'set',
    url: cells,
    values: [['', '']],
    message: who + "'s phone was reset. They can link a phone again with their PIN.",
  } }];
}

return reject('Unknown action "' + action + '".');"""


def patch_roster(workflow: dict) -> dict:
    w = copy.deepcopy(workflow)
    plan = _node(w, "Plan")["parameters"]
    if "linkPhone" in plan["jsCode"]:
        raise SystemExit("roster: the Clock app changes are already in this workflow")
    plan["jsCode"] = _swap(plan["jsCode"], PLAN_END_OLD, PLAN_END_NEW, "Plan: end")

    read = _node(w, "Read Roster")["parameters"]
    read["url"] = _swap(read["url"], "Employees!A%3AE", "Employees!A%3AG", "Read Roster: range")

    refused = _node(w, "Respond Refused")["parameters"]
    refused["responseBody"] = _swap(
        refused["responseBody"],
        "JSON.stringify({ ok: false, error: $('Plan').first().json.message })",
        "JSON.stringify({ ok: false, error: $('Plan').first().json.message, flag: $('Plan').first().json.flag })",
        "Respond Refused",
    )
    return w


def _rewrite(path: Path, patch) -> None:
    workflow = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(patch(workflow), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"patched {path.name}")


if __name__ == "__main__":
    if sys.argv[1:]:
        raise SystemExit(__doc__)
    _rewrite(HERE / "clock-in-out.workflow.json", patch_clock)
    _rewrite(HERE / "roster.workflow.json", patch_roster)
