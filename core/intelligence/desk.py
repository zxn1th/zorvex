"""Private company and personal records in the authenticated owner's database."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from core.local_time import INDIA, now_india
from memory.vault import PREFIX, make_unsealer, seal


class InvalidRequest(ValueError):
    """A missing or conflicting input the user can resolve."""


_KPI = {"value", "target", "unit", "direction"}
_FIELDS = {"title", "details", "owner", "priority", "due", "blocker"} | _KPI
_ALLOWED = {
    "brief": set(), "list": {"status", "kind", "owner", "offset"},
    "add": {"kind"} | _FIELDS, "update": {"id"} | _FIELDS,
    "get": {"id"}, "complete": {"id"}, "reopen": {"id"},
}


def _clean(text):
    return " ".join(text.split())


def _inputs(params):
    p = {k: _clean(v) if isinstance(v, str) else v for k, v in params.items()}
    if not p["workspace"]:
        raise InvalidRequest("Which company, or the personal workspace?")
    action = p["action"]
    if p.keys() - {"action", "workspace"} - _ALLOWED[action]:
        raise InvalidRequest(f"Use only the fields for {action}. List records to find an ID.")
    if "id" in _ALLOWED[action] and not p.get("id"):
        raise InvalidRequest("Which record ID? Use list in this workspace first.")
    if action == "add" and (not p.get("kind") or not p.get("title")):
        raise InvalidRequest("Which kind of record and what title should I save?")
    if action == "update" and not _FIELDS.intersection(p):
        raise InvalidRequest("What should I change on this record?")
    if "title" in p and not p["title"]:
        raise InvalidRequest("Provide a nonempty title.")
    if p.get("due"):
        try:
            if date.fromisoformat(p["due"]).isoformat() != p["due"]:
                raise ValueError()
        except ValueError:
            raise InvalidRequest("Use a valid due date in YYYY-MM-DD format.") from None
    return p


def _scope(db, directory, decrypt, workspace, create):
    # Only random identifiers are indexed in plaintext. Resolve an exact,
    # case-insensitive name before accessing the records of one workspace.
    db.execute("CREATE TABLE IF NOT EXISTS executive_workspaces_v1 "
               "(id TEXT PRIMARY KEY, name TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS executive_desk_v1 "
               "(id TEXT PRIMARY KEY, scope TEXT NOT NULL REFERENCES executive_workspaces_v1(id), "
               "payload TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS executive_scope_v1 ON executive_desk_v1(scope)")
    for identifier, name in db.execute("SELECT id,name FROM executive_workspaces_v1"):
        if not name.startswith(PREFIX):
            raise RuntimeError("Invalid workspace storage.")
        if decrypt(name).casefold() == workspace.casefold():
            return identifier
    if create:
        identifier = uuid.uuid4().hex
        db.execute("INSERT INTO executive_workspaces_v1 VALUES (?,?)",
                   (identifier, seal(workspace, directory)))
        return identifier
    return None


def _decode(row, decrypt, workspace):
    if row is None:
        raise InvalidRequest("That ID wasn't found here. List records in this workspace.")
    identifier, payload = row
    if not payload.startswith(PREFIX):
        raise RuntimeError("Invalid desk storage.")
    record = json.loads(decrypt(payload))
    if record["id"] != identifier or record["workspace"].casefold() != workspace.casefold():
        raise RuntimeError("The record and workspace do not match.")
    return record


def _changed(record, p, stamp):
    if p["action"] in ("complete", "reopen"):
        record["status"] = "completed" if p["action"] == "complete" else "open"
    else:
        if record["status"] != "open":
            raise InvalidRequest("Reopen this completed record before updating it.")
        if record["kind"] != "kpi" and _KPI.intersection(p):
            raise InvalidRequest("Use KPI fields only for a KPI record.")
        if "value" in record:
            if "unit" in p and p["unit"] != record.get("unit", ""):
                raise InvalidRequest("Use a new KPI for a new unit so the trend stays comparable.")
            if "value" in p:
                record["previous"] = record["value"]
        record.update({k: p[k] for k in _FIELDS.intersection(p)})
        if record["kind"] == "kpi":
            if "value" not in record:
                raise InvalidRequest("What is the current KPI value?")
            if "target" in record and "direction" not in record:
                raise InvalidRequest("Is higher or lower better for this KPI?")
            if "value" in p:
                record["measured"] = stamp
    record["updated"] = stamp
    return record


def _missed(r):
    if "target" not in r:
        return False
    return r["value"] < r["target"] if r["direction"] == "higher" else r["value"] > r["target"]


def _rank(r, today):
    due = r.get("due") or "9999-12-31"
    needs_attention = bool(r.get("blocker")) or due <= today or _missed(r)
    return (r["status"] != "open", not needs_attention,
            ("high", "normal", "low").index(r["priority"]), due, r["id"])


def _line(r, today, full=False):
    parts = [f'{r["kind"].upper()} [{r["id"]}] {r["title"]}', r["status"], r["priority"]]
    if r.get("owner"):
        parts.append("owner " + r["owner"])
    if r.get("due"):
        overdue = r["status"] == "open" and r["due"] < today
        parts.append(("OVERDUE " if overdue else "due ") + r["due"])
    if r.get("blocker"):
        parts.append("blocker " + r["blocker"])
    if r["kind"] == "kpi":
        parts.append(f'{r["value"]} {r.get("unit", "")}'.strip() + " measured " + r["measured"])
        if "previous" in r:
            delta = Decimal(str(r["value"])) - Decimal(str(r["previous"]))
            parts.append(f'change {delta:+} from {r["previous"]}')
        if "target" in r:
            relation = ">=" if r["direction"] == "higher" else "<="
            gap = abs(Decimal(str(r["target"])) - Decimal(str(r["value"])))
            verdict = f"off target by {gap}" if _missed(r) else "on target"
            parts.append(f'target {relation} {r["target"]}, {verdict}')
    if r.get("details"):
        details = r["details"]
        parts.append(details if full or len(details) <= 120 else details[:119] + "…")
    if full:
        parts.append("updated " + r["updated"])
    return " | ".join(parts)


def _agenda(db, decrypt, now):
    """Read the existing local schedule without invoking reminder job migration."""
    day = now.date().isoformat()
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    lines = []
    if "daily_schedule_v1" in tables:
        rows = db.execute(
            "SELECT service_date,start_time,end_date,end_time,activity FROM daily_schedule_v1 "
            "WHERE status='planned' AND service_date<=? AND end_date>=? "
            "AND NOT (end_date=? AND end_time IN ('00:00','24:00')) "
            "ORDER BY service_date,start_time,id LIMIT 9", (day, day, day))
        last_end = "00:00"
        for start_day, start, end_day, end, activity in rows:
            start = "00:00" if start_day < day else start
            end = "24:00" if end_day > day else datetime.strptime(end, "%H:%M").strftime("%H:%M")
            if start >= end:
                continue
            if len(lines) == 8:
                lines.append("More blocks available in daily_schedule.")
                break
            conflict = "CONFLICT " if start < last_end else ""
            lines.append(f"{conflict}{start}–{end} {_clean(decrypt(activity))[:64]}")
            last_end = max(last_end, end)
    lines.insert(0, "Today's planned blocks" if lines else "No blocks found for today.")
    if "reminders" in tables:
        tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=INDIA)
        rows = db.execute(
            "SELECT due,message FROM reminders WHERE status IN ('scheduled','scheduled_event') "
            "AND julianday(due)>=julianday(?) AND julianday(due)<julianday(?) "
            "ORDER BY julianday(due),id LIMIT 6", (now.isoformat(), tomorrow.isoformat()))
        for i, (due, message) in enumerate(rows):
            if i == 5:
                lines.append("More reminders available in reminder.")
                break
            when = datetime.fromisoformat(due).astimezone(INDIA)
            lines.append(f"Reminder due {when:%H:%M} {_clean(message)[:64]}")
    return lines


def _summary(db, scope, p, decrypt, now, cancellation):
    today = now.date().isoformat()
    records = []
    for row in db.execute("SELECT id,payload FROM executive_desk_v1 WHERE scope=?", (scope,)):
        if cancellation is not None:
            cancellation.check()
        r = _decode(row, decrypt, p["workspace"])
        if p.get("status", "open") not in ("all", r["status"]):
            continue
        if p.get("kind", r["kind"]) != r["kind"]:
            continue
        if "owner" in p and r.get("owner", "").casefold() != p["owner"].casefold():
            continue
        records.append(r)
    records.sort(key=lambda r: _rank(r, today))
    lines = [f'{len(records)} matching records ({p.get("status", "open")})']
    if p["action"] == "brief":
        late = sum(bool(r.get("due")) and r["due"] < today for r in records)
        blocked = sum(bool(r.get("blocker")) for r in records)
        missed = sum(map(_missed, records))
        lines.append(f"{late} overdue, {blocked} blocked, {missed} KPI{'s' if missed != 1 else ''} off target")
        if p["workspace"].casefold() == "personal":
            lines.extend(_agenda(db, decrypt, now))

    # Bound the escaped size too. The runtime stores JSON and the next
    # task_document_create step accepts at most 20 KB of UTF-8.
    offset = p.get("offset", 0)
    size = 0
    for index, record in enumerate(records[offset:], start=offset):
        line = _line(record, today)
        size += len(json.dumps(line))
        if index - offset >= 12 or size > 12_000:
            lines.append(f"More records available. Continue list at offset {index}.")
            break
        lines.append(line)
    return lines


def execute(parameters, authority, cancellation=None):
    def check():
        authority.check(write=True, admin=True)
        if cancellation is not None:
            cancellation.check()

    check()
    p = _inputs(parameters)
    action, workspace = p["action"], p["workspace"]
    auth = authority.policy.auth
    directory = auth.path.parent
    decrypt = make_unsealer(directory)
    writing = action in ("add", "update", "complete", "reopen")
    with auth.connect() as db:
        db.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
        check()
        now = now_india()
        stamp = now.isoformat(timespec="seconds")
        scope = _scope(db, directory, decrypt, workspace, action == "add")
        identifier = p.get("id", "")
        if action in ("brief", "list"):
            lines = _summary(db, scope, p, decrypt, now, cancellation)
        else:
            def read():
                row = db.execute("SELECT id,payload FROM executive_desk_v1 WHERE scope=? AND id=?",
                                 (scope, identifier)).fetchone()
                return _decode(row, decrypt, workspace)

            if action == "add":
                identifier = uuid.uuid4().hex[:12]
                record = {"id": identifier, "workspace": workspace, "kind": p["kind"],
                          "status": "open", "priority": "normal"}
            else:
                record = read()
            if writing:
                expected = _changed(record, p, stamp)
                payload = seal(json.dumps(expected, ensure_ascii=False, allow_nan=False), directory)
                if action == "add":
                    db.execute("INSERT INTO executive_desk_v1 VALUES (?,?,?)", (identifier, scope, payload))
                else:
                    db.execute("UPDATE executive_desk_v1 SET payload=? WHERE scope=? AND id=?",
                               (payload, scope, identifier))
                record = read()
                if record != expected:
                    raise RuntimeError("Desk read-back failed. Changes rolled back.")
            lines = [_line(record, now.date().isoformat(), full=True)]
        check()  # Revocation or cancellation before commit rolls back the change.
    text = "\n".join([f"{workspace} — {action} — {stamp}", *lines])
    return {"action": action, "workspace": workspace, "id": identifier, "text": text,
            "sha256": hashlib.sha256(text.encode()).hexdigest()}


def verify(inputs, report):
    """Only hand off a report matching the requested workspace, action and ID."""
    workspace = _clean(inputs["workspace"])
    action = inputs["action"]
    identifier = report["id"]
    text = report["text"]
    return (
        report["workspace"] == workspace and report["action"] == action
        and text.startswith(f"{workspace} — {action} — ")
        and (action == "add" or identifier == _clean(inputs.get("id", "")))
        and (action in ("brief", "list") or (bool(identifier) and f"[{identifier}]" in text))
        and report["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    )
