# -*- coding: utf-8 -*-
"""Calculational logic for the JUI quantity dashboard. Pure standard library.

The task feed (type=task) has one row per history event, so a task appears once per event.
Every number on the page is derived here; the page only sums what this module emits.

  Table 1  raw          every feed row as delivered, customField flattened to "cf.<name>"
  Table 2  tasks        parent != True, taskType in data.taskTypes (Construction), one row per guid
                        (the row with the latest historyDateTime), plus derived columns:
                        subtrade (customField.Subtrade), unit (normalised), area / subLocation
                        (location split on data.location.delimiter)
  Table 3  planned/day  each Table 2 task's totalQuantity spread evenly over every calendar day
                        from plannedStartDate to plannedEndDate (both inclusive)
  Table 4  actual/day   actualQuantity spread evenly over actualStartDate..actualEndDate for
                        Complete tasks, and actualStartDate..today for Started tasks

KPIs (computed per filter context on the page from metrics.facts.tasks):
  1. per subtrade and unit: total quantity, planned to date (Table 3 up to today), actual
     quantity, variance = total - actual
  2. per area and sub-location: activities by status and quantities by unit

Entry points used by build/build.py:
  build_tables(rows, data, today) -> {"raw", "tasks", "planned", "actual"}
  write_tables(tables, out_dir, published_dir)
  compute(tables, data, today)     -> metrics embedded in the page
  invariants(tables, metrics)      -> list of problems (empty when consistent)
"""
from __future__ import annotations

import csv
import json
import os
import re
from difflib import SequenceMatcher
from collections import Counter
from datetime import date, datetime, timedelta

DATE_FORMATS = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d")
# the Schedule Start / Schedule Finish custom fields are typed by hand: 11-Mar-26, 15-Mar-2026, 1-June-26, 3-Sept-26
DAY_MON_YEAR = re.compile(r"^(\d{1,2})[-/ ]([A-Za-z]{3,9})[-/ ](\d{2}|\d{4})$")
MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}

# Table 2 columns written to CSV, in order. Table 1 keeps every feed column.
TASK_COLUMNS = [
    "guid", "taskId", "taskName", "taskType", "status", "subtrade", "lapPlan", "elementId", "joinKey", "trade", "location", "area",
    "subLocation", "organisation", "owner", "emailID", "unit", "quantityUnits", "totalQuantity",
    "actualQuantity", "variance", "percentComplete", "plannedStartDate", "plannedEndDate",
    "actualStartDate", "actualEndDate", "scheduleStart", "scheduleFinish", "forecastFinish", "forecastSource", "plannedDuration", "plannedCompletionWeek",
    "actualCompletionWeek", "parentGUID", "taskPriority", "description", "notes", "critical", "criticalSource",
]
# never published next to the page (personal data / free text that may hold it)
PRIVATE_COLUMNS = ("emailID", "description", "notes")
DAY_COLUMNS = ["date", "guid", "taskId", "taskName", "subtrade", "area", "subLocation", "unit", "status"]


# ----------------------------------------------------------------------------- parsing

def parse_dt(value) -> datetime | None:
    s = (value or "").strip() if isinstance(value, str) else ""
    if not s:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    m = DAY_MON_YEAR.match(s)
    if m and m.group(2)[:3].lower() in MONTHS:
        year = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
        try:
            return datetime(year, MONTHS[m.group(2)[:3].lower()], int(m.group(1)))
        except ValueError:
            return None
    return None


def parse_date(value) -> date | None:
    d = parse_dt(value)
    return d.date() if d else None


def num(value) -> float:
    try:
        return float(value) if value not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def clean_label(value, aliases: dict) -> str:
    """Collapse whitespace and spaces around hyphens, then apply the alias map."""
    s = re.sub(r"\s+", " ", str(value or "")).strip()
    s = re.sub(r"\s*-\s*", "-", s)
    return aliases.get(s, s)


def split_location(location: str, cfg: dict) -> tuple[str, str]:
    """Location -> (area, sub-location), in this order:
      1. a building token anywhere in the value (cfg.tokenRules, e.g. DC-1 / DC-2A -> "DC Building",
         DG-1 -> "DG Building") wins, whatever prefix or suffix surrounds it: 'SS_DC-2A' and
         'DC Building_DC-2A' both give ('DC Building', 'DC-2A');
      2. otherwise split on the delimiter: 'GIS_Transformer Yard' -> ('GIS', 'Transformer Yard'),
         and a bare value is the whole area: 'GIS' -> ('GIS', 'Whole area');
      3. the area part goes through cfg.areaAliases: 'ED' -> 'External Development'."""
    loc = re.sub(r"\s+", " ", location or "").strip()
    blank = cfg.get("blank", "Unassigned")
    if not loc:
        return blank, blank
    for rule in cfg.get("tokenRules") or []:
        m = re.search(rule["pattern"], loc, re.I)
        if m:
            token = re.sub(r"[\s_]+", "-", m.group(0).strip()).upper()
            token = re.sub(r"^([A-Z]+)-?(\d)", r"\1-\2", token)  # DC1 / DC 1 / dc-1 -> DC-1
            return rule["area"], token
    area, sep, rest = loc.partition(cfg.get("delimiter", "_"))
    area = area.strip() or blank
    area = (cfg.get("areaAliases") or {}).get(area, area)
    return area, (rest.strip() if sep and rest.strip() else cfg.get("wholeArea", "Whole area"))


# ----------------------------------------------------------------------------- history

# (kind, pattern) in priority order; the first match wins. kind drives the colour on the page.
HISTORY_KINDS = [
    ("late", re.compile(r"\b(started|completed) late\b|scheduled to start late", re.I)),
    ("good", re.compile(r"\b(started|completed) (early|on time)\b", re.I)),
    ("reschedule", re.compile(r"\brescheduled\b|\b(start|end) date changed\b", re.I)),
    ("quantity", re.compile(r"\b(total|actual) changed\b", re.I)),
]
TASK_PREFIX = re.compile(r"^Task '.*?'\s+")
NOTE = re.compile(r"\bNote(?: added)?:\s*(.*)$", re.I | re.S)
EMAIL = re.compile(r"[\w.%+-]+@[\w.-]+\.[a-z]{2,}", re.I)


def history_event(r: dict) -> list:
    """[ISO datetime, kind, text without the "Task '<name>'" prefix, note]."""
    text = EMAIL.sub("[email]", re.sub(r"\s+", " ", r.get("activityHistory") or "").strip())
    kind = next((k for k, p in HISTORY_KINDS if p.search(text)), "info")
    m = NOTE.search(text)
    note = m.group(1).strip(" .,") if m else ""
    body = TASK_PREFIX.sub("", text[:m.start()] if m else text).strip(" .")
    d = parse_dt(r.get("historyDateTime"))
    return [d.isoformat(timespec="minutes") if d else "", kind, body[:1].upper() + body[1:], note]


# ----------------------------------------------------------------------------- tables

def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def join_key(area: str, sub: str, subtrade: str, lap: str) -> str | None:
    """area | sub-location | subtrade | LAP Plan, compared without case or spacing differences.
    None unless the task carries both a Subtrade and a LAP Plan (the join needs all four)."""
    if not (subtrade and lap):
        return None
    norm = lambda v: re.sub(r"\s*-\s*", "-", re.sub(r"\s+", " ", str(v or "")).strip()).lower()
    return " | ".join(norm(v) for v in (area, sub, subtrade, lap))


def table_raw(rows: list[dict]) -> list[dict]:
    """Table 1: every row, customField expanded to cf.<name>, prerequisites as JSON text."""
    out = []
    for r in rows:
        flat = {}
        for k, v in r.items():
            if k == "customField":
                for ck, cv in (v or {}).items():
                    flat["cf." + str(ck)] = cv
            elif isinstance(v, (list, dict)):
                flat[k] = json.dumps(v, ensure_ascii=False) if v else ""
            else:
                flat[k] = v
        out.append(flat)
    return out


def critical_flag(cf, data: dict) -> str | None:
    """The task custom field data.criticalField ("Critical Activity"): "Yes", "No", or None when not set."""
    v = str((cf or {}).get(data.get("criticalField", "Critical Activity")) or "").strip().lower()
    return "Yes" if v in ("yes", "y", "true", "1") else "No" if v in ("no", "n", "false", "0") else None


def subtrade_raw(r: dict, data: dict):
    """The subtrade value: the task column data.subtradeColumn when set (e.g. "trade"), else the
    custom field data.subtradeField."""
    col = data.get("subtradeColumn")
    return r.get(col) if col else (r.get("customField") or {}).get(data.get("subtradeField", "Subtrade"))


def location_parts(location, cfg: dict, cf: dict | None = None) -> tuple[str, str]:
    """VisiLean location path -> (area, sub-location): the area is the building, from the custom
    field cfg.areaField (e.g. "Building") or else the location's first level; the sub-location is the
    next cfg.subLevels levels. 'DC Building > Second Floor > DC-4' -> ('DC Building', 'Second Floor').
    A one-level location is the whole area; no building and no location is unassigned."""
    parts = [p.strip() for p in str(location or "").split(cfg.get("delimiter", " > ")) if p.strip()]
    area = _clean((cf or {}).get(cfg["areaField"])) if cfg.get("areaField") else ""
    area = area or (parts[0] if parts else cfg.get("blank", "Unassigned"))
    sub = cfg.get("delimiter", " > ").join(parts[1:1 + int(cfg.get("subLevels", 1))])
    return area, sub or (cfg.get("wholeArea", "Whole area") if parts else cfg.get("blank", "Unassigned"))


def table_tasks(rows: list[dict], data: dict, src: dict | None = None) -> list[dict]:
    """Table 2: parents and non-Construction tasks removed, de-duplicated by guid.
    src (data.quantitySource, the P6 master schedule as the quantity feed): total quantity and unit
    from the task's own totalQuantity / quantityUnits, leaving out units in src.excludeUnits (the
    "100 Units" placeholder); actual quantity = total x percent complete (100 once Complete);
    subtrade from the task column src.subtradeColumn (trade); area = the building (first level of
    the location) and sub-location the next level (src.location); forecast finish = the activity's
    own baseline finish."""
    types = set(data.get("taskTypes") or ["Construction"])
    unit_alias = data.get("unitAliases") or {}
    sub_alias = data.get("subtradeAliases") or {}
    loc_cfg = data.get("location") or {}
    sched = data.get("scheduleFields") or {}
    lap_field = data.get("lapField", "LAP Plan")
    latest: dict[str, dict] = {}
    history: dict[str, list] = {}
    for r in rows:
        if data.get("excludeParents", True) and r.get("parent") is True:
            continue
        if r.get("taskType") not in types or not r.get("guid"):
            continue
        g = r["guid"]
        if (r.get("activityHistory") or "").strip():
            history.setdefault(g, []).append(history_event(r))
        seen = latest.get(g)
        if seen is None or (parse_dt(r.get("historyDateTime")) or datetime.min) > (parse_dt(seen.get("historyDateTime")) or datetime.min):
            latest[g] = r
    skip_units = {str(u).strip().lower() for u in (src or {}).get("excludeUnits") or []}
    out = []
    for r in latest.values():
        area, sub = location_parts(r.get("location"), {**loc_cfg, **src["location"]}, r.get("customField")) if src and src.get("location") else split_location(r.get("location"), loc_cfg)
        tq, aq = num(r.get("totalQuantity")), num(r.get("actualQuantity"))
        units = r.get("quantityUnits")
        if src:
            if str(units or "").strip().lower() in skip_units or tq <= 0:
                continue
            if src.get("actualFromPercent"):
                pct = 100.0 if r.get("status") == "Complete" else max(0.0, min(100.0, num(r.get("percentComplete"))))
                aq = round(tq * pct / 100, 6)
        t = {k: r.get(k) for k in TASK_COLUMNS if k in r}
        for k in ("plannedStartDate", "plannedEndDate", "actualStartDate", "actualEndDate"):
            d = parse_date(r.get(k))
            t[k] = d.isoformat() if d else None
        cf = r.get("customField") or {}
        subtrade = clean_label(subtrade_raw(r, {**data, **{k: src[k] for k in ("subtradeColumn", "subtradeField") if k in src}} if src else data), sub_alias)
        lap = re.sub(r"\s+", " ", str(cf.get(lap_field) or "")).strip()
        t.update({
            "subtrade": subtrade or data.get("noSubtrade", "Unassigned"),
            "lapPlan": lap or None,
            "critical": critical_flag(cf, data), "criticalSource": "task" if critical_flag(cf, data) else None,
            "elementId": re.sub(r"\s+", "", str(cf.get(data.get("elementIdField", "Element ID")) or "")) or None,
            "joinKey": None if src else join_key(area, sub, subtrade, lap),
            "unit": clean_label(units, unit_alias) or data.get("noUnit", "No unit"),
            "quantityUnits": units,
            "percentComplete": (100 if r.get("status") == "Complete" else max(0, min(100, r.get("percentComplete") or 0))) if src and src.get("actualFromPercent") else r.get("percentComplete"),
            "baselineEnd": _iso(parse_date(r.get("baselineEndDate"))) if src and src.get("forecast") == "baseline" else None,
            "baselineStart": _iso(parse_date(r.get("baselineStartDate"))), "baselineFinish": _iso(parse_date(r.get("baselineEndDate"))),
            "area": area, "subLocation": sub,
            "scheduleStart": _iso(parse_date((r.get("customField") or {}).get(sched.get("start", "Schedule Start")))),
            "scheduleFinish": _iso(parse_date((r.get("customField") or {}).get(sched.get("finish", "Schedule Finish")))),
            "totalQuantity": tq, "actualQuantity": aq, "variance": round(tq - aq, 6),
            "_history": sorted(history.get(r["guid"], []), key=lambda e: e[0]),
        })
        out.append(t)
    out.sort(key=lambda t: (t["plannedStartDate"] or "", str(t.get("taskId") or "")))
    return out


def _spread(task: dict, start: date, end: date, qty: float, key: str) -> list[dict]:
    if end < start:
        end = start
    days = (end - start).days + 1
    per = qty / days
    base = {k: task.get(k) for k in DAY_COLUMNS if k != "date"}
    return [{"date": (start + timedelta(i)).isoformat(), **base, key: per} for i in range(days)]


def actual_window(task: dict, today: date) -> tuple[date, date] | None:
    """Complete: actual start..actual end. Started: actual start..today. Otherwise none."""
    a_s = date.fromisoformat(task["actualStartDate"]) if task.get("actualStartDate") else None
    if not a_s:
        return None
    if task.get("status") == "Complete" and task.get("actualEndDate"):
        return a_s, date.fromisoformat(task["actualEndDate"])
    if task.get("status") == "Started":
        return a_s, max(a_s, today)
    return None


def table_planned(tasks: list[dict]) -> list[dict]:
    """Table 3: total quantity per day over the planned window."""
    out = []
    for t in tasks:
        if t.get("plannedStartDate") and t.get("plannedEndDate"):
            out += _spread(t, date.fromisoformat(t["plannedStartDate"]), date.fromisoformat(t["plannedEndDate"]),
                           t["totalQuantity"], "plannedQty")
    return out


def table_actual(tasks: list[dict], today: date) -> list[dict]:
    """Table 4: actual quantity per day over the actual window."""
    out = []
    for t in tasks:
        w = actual_window(t, today)
        if w:
            out += _spread(t, w[0], w[1], t["actualQuantity"], "actualQty")
    return out


def build_tables(rows: list[dict], data: dict, today: date, src: dict | None = None) -> dict:
    tasks = table_tasks(rows, data, src)
    return {"raw": table_raw(rows), "tasks": tasks, "planned": table_planned(tasks), "actual": table_actual(tasks, today)}


# ----------------------------------------------------------------------------- output

def _write_csv(path: str, rows: list[dict], columns: list[str] | None = None) -> None:
    if columns is None:
        columns, seen = [], set()
        for r in rows:
            for k in r:
                if k not in seen:
                    seen.add(k)
                    columns.append(k)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 6) if isinstance(v, float) else v) for k, v in r.items()})


TABLE_FILES = {
    "raw": "table1_raw.csv",
    "tasks": "table2_tasks.csv",
    "planned": "table3_planned_daily.csv",
    "actual": "table4_actual_daily.csv",
}


def write_tables(tables: dict, out_dir: str, published_dir: str | None = None) -> None:
    """All four tables to out_dir (local / CI artifact). Tables 2-4 also to published_dir,
    without the private columns; Table 1 is never published."""
    _write_csv(os.path.join(out_dir, TABLE_FILES["raw"]), tables["raw"])
    _write_csv(os.path.join(out_dir, TABLE_FILES["tasks"]), tables["tasks"], TASK_COLUMNS)
    _write_csv(os.path.join(out_dir, TABLE_FILES["planned"]), tables["planned"], DAY_COLUMNS + ["plannedQty"])
    _write_csv(os.path.join(out_dir, TABLE_FILES["actual"]), tables["actual"], DAY_COLUMNS + ["actualQty"])
    if published_dir:
        public = [c for c in TASK_COLUMNS if c not in PRIVATE_COLUMNS]
        _write_csv(os.path.join(published_dir, TABLE_FILES["tasks"]), tables["tasks"], public)
        _write_csv(os.path.join(published_dir, TABLE_FILES["planned"]), tables["planned"], DAY_COLUMNS + ["plannedQty"])
        _write_csv(os.path.join(published_dir, TABLE_FILES["actual"]), tables["actual"], DAY_COLUMNS + ["actualQty"])


# ----------------------------------------------------------------------------- metrics

def delay_days(planned: str | None, actual: str | None, today: date) -> int | None:
    """Days late (+) or early (-) against plan. Without an actual date: days overdue so far
    once the planned date has passed, else None (not due yet)."""
    if not planned:
        return None
    p = date.fromisoformat(planned)
    if actual:
        return (date.fromisoformat(actual) - p).days
    return (today - p).days if today > p else None


def status_group(status: str, data: dict) -> str:
    return (data.get("statusGroups") or {}).get(status, "notStarted")


def compute(tables: dict, data: dict, today: date) -> dict:
    """The page payload. facts.tasks carries one row per Table 2 task with its daily planned
    rate (pr) over [ps, pe] and daily actual rate (ar) over [as, ax]; summing pr / ar over a
    date range reproduces Table 3 / Table 4 for any filter, so the page never re-derives."""
    tasks = tables["tasks"]
    facts = []
    for t in tasks:
        ps, pe = t.get("plannedStartDate"), t.get("plannedEndDate")
        pdays = (date.fromisoformat(pe) - date.fromisoformat(ps)).days + 1 if ps and pe else 0
        if pdays < 1 and ps:
            pe, pdays = ps, 1
        w = actual_window(t, today)
        adays = (w[1] - w[0]).days + 1 if w else 0
        facts.append({
            "id": t.get("taskId"), "n": t.get("taskName"), "st": t["subtrade"], "u": t["unit"],
            "a": t["area"], "sl": t["subLocation"], "s": t.get("status"), "g": status_group(t.get("status"), data),
            "tq": t["totalQuantity"], "aq": t["actualQuantity"], "pc": t.get("percentComplete"),
            "ps": ps, "pe": pe, "pr": (t["totalQuantity"] / pdays) if pdays else 0,
            "as": t.get("actualStartDate"), "ae": t.get("actualEndDate"),
            "bs": t.get("baselineStart"), "be": t.get("baselineFinish"),
            "ax": w[1].isoformat() if w else None, "ar": (t["actualQuantity"] / adays) if adays else 0,
            "od": bool(pe and pe < today.isoformat() and t.get("status") != "Complete"),
            "sd": delay_days(ps, t.get("actualStartDate"), today),
            "fd": delay_days(pe, t.get("actualEndDate") if t.get("status") == "Complete" else None, today),
            "pd": pdays or None, "ad": adays or None,
            "o": (t.get("owner") or "").strip() or None, "org": t.get("organisation") or None,
            "tr": t.get("trade") or None, "loc": t.get("location") or None,
            "pri": t.get("taskPriority") or None, "wk": t.get("plannedCompletionWeek") or None,
            "ss": t.get("scheduleStart"), "sf": t.get("scheduleFinish"),
            "cr": t.get("critical"),
            "h": t.get("_history") or [],
        })
    groups = Counter(f["g"] for f in facts)
    n = len(facts)
    dates = [d for f in facts for d in (f["ps"], f["pe"], f["as"], f["ax"]) if d]
    return {
        "today": today.isoformat(),
        "totals": {
            "rawRows": len(tables["raw"]), "tasks": n,
            "complete": groups.get("complete", 0), "started": groups.get("started", 0),
            "notStarted": groups.get("notStarted", 0),
            "completePct": round(100 * groups.get("complete", 0) / n, 1) if n else None,
            "overdue": sum(1 for f in facts if f["od"]),
            "subtrades": len({f["st"] for f in facts}), "areas": len({f["a"] for f in facts}),
            "plannedDays": len(tables["planned"]), "actualDays": len(tables["actual"]),
        },
        "range": {"from": min(dates) if dates else None, "to": max(dates) if dates else None},
        "facts": {"tasks": facts},
    }


def apply_forecast(metrics: dict, tasks: list[dict], join_rows: list[dict] | None) -> None:
    """Forecast finish of each Table 2 activity, written to the task (forecastFinish /
    forecastSource) and to its page fact (fc / fs):
      1. the baseline end of the JUI-1A master task(s) with the same join key (area | sub-location |
         subtrade | LAP Plan), when the master schedule has one, or the activity's own baseline
         end when the master schedule is the quantity feed (baselineEnd)  -> source "baseline"
      2. otherwise the activity's Schedule Finish custom field           -> source "schedule"
      3. otherwise none."""
    base = {r["joinKey"]: r["baselineEnd"] for r in join_rows or [] if r.get("match") == "both" and r.get("baselineEnd")}
    for f, t in zip(metrics["facts"]["tasks"], tasks):  # facts are built from tasks in the same order
        b = (base.get(t.get("joinKey")) if t.get("joinKey") else None) or t.get("baselineEnd")
        fc, src = (b, "baseline") if b else ((t["scheduleFinish"], "schedule") if t.get("scheduleFinish") else (None, None))
        t["forecastFinish"], t["forecastSource"] = fc, src
        f["fc"], f["fs"] = fc, src
    metrics["totals"]["forecastBaseline"] = sum(1 for t in tasks if t["forecastSource"] == "baseline")
    metrics["totals"]["forecastSchedule"] = sum(1 for t in tasks if t["forecastSource"] == "schedule")


def apply_critical(metrics: dict, tasks: list[dict], join_rows: list[dict] | None) -> None:
    """A Table 2 activity without its own Critical Activity field takes the master schedule's: "Yes" when
    any master activity with the same join key (area | sub-location | subtrade | LAP Plan) is critical,
    "No" when it matches only non-critical ones (criticalSource "master"); unmatched stays unset."""
    by = {r["joinKey"]: r["masterCritical"] for r in join_rows or [] if r.get("match") == "both"}
    for f, t in zip(metrics["facts"]["tasks"], tasks):
        if t.get("critical") or t.get("joinKey") not in by:
            continue
        t["critical"], t["criticalSource"] = ("Yes" if by[t["joinKey"]] else "No"), "master"
        f["cr"] = t["critical"]
    metrics["totals"]["critical"] = sum(1 for t in tasks if t.get("critical") == "Yes")


def project_status(metrics: dict) -> str | None:
    t = (metrics or {}).get("totals") or {}
    if not t.get("tasks"):
        return None
    if t["complete"] == t["tasks"]:
        return "Completed"
    return "Started" if t["complete"] or t["started"] else "Not started"


def invariants(tables: dict, metrics: dict) -> list[str]:
    """Tables 3 and 4 must sum back to Table 2's quantities, and nothing may be lost in dedupe."""
    problems = []
    tasks = tables["tasks"]
    if len({t["guid"] for t in tasks}) != len(tasks):
        problems.append("Table 2 has duplicate guids")
    planned = sum(r["plannedQty"] for r in tables["planned"])
    expect = sum(t["totalQuantity"] for t in tasks if t.get("plannedStartDate") and t.get("plannedEndDate"))
    if abs(planned - expect) > 1e-6 * max(1.0, abs(expect)):
        problems.append("Table 3 sums to %.4f, Table 2 total quantity is %.4f" % (planned, expect))
    actual = sum(r["actualQty"] for r in tables["actual"])
    by_rate = sum(f["ar"] * ((date.fromisoformat(f["ax"]) - date.fromisoformat(f["as"])).days + 1)
                  for f in metrics["facts"]["tasks"] if f["ax"])
    if abs(actual - by_rate) > 1e-6 * max(1.0, abs(actual)):
        problems.append("Table 4 (%.4f) does not match the page's actual rates (%.4f)" % (actual, by_rate))
    return problems


# ============================================================================= S-curve projects
# A weightage project (project.json "kind": "scurve", e.g. JUI-1A) is the master schedule:
#
#   Master    parent != True, one row per guid (latest history event); area / sub-location split
#             as above; weightage from the custom field data.scurve.weightField (or
#             data.scurve.defaultWeight when a task has no value, e.g. 1 for JUI02); earned weightage
#             = weightage x percentComplete / 100
#   Baseline  each task's weightage spread evenly over baselineStartDate..baselineEndDate
#   Planned   each task's weightage spread evenly over plannedStartDate..plannedEndDate (the
#             current plan)
#   Actual    each task's earned weightage spread evenly over actualStartDate..actualEndDate, or
#             actualStartDate..today while it has no actual end
#   Join      master keys (area | sub-location | subtrade | LAP Plan) against the linked quantity
#             project's Table 2 (data.scurve.join.project, e.g. JUI), both sides summed per key
#
# S-curve % = cumulative weightage / total weightage of the tasks in view that have a baseline.

SCURVE_COLUMNS = [
    "guid", "taskId", "taskName", "taskType", "status", "location", "area", "subLocation",
    "subtrade", "lapPlan", "joinKey", "sCurveGroup", "constructionPhase", "trade", "organisation",
    "owner", "weightage", "percentComplete", "earnedWeightage", "baselineStartDate",
    "baselineEndDate", "plannedStartDate", "plannedEndDate", "actualStartDate", "actualEndDate",
    "parentGUID", "critical",
]
SCURVE_DAY_COLUMNS = ["date", "guid", "taskId", "taskName", "area", "subLocation", "sCurveGroup", "constructionPhase"]
JOIN_COLUMNS = [
    "match", "area", "subLocation", "subtrade", "lapPlan", "joinKey",
    "masterTasks", "weightage", "earnedWeightage", "masterPctEarned", "baselineStart", "baselineEnd",
    "masterActualStart", "masterActualEnd",
    "linkedActivities", "linkedComplete", "linkedPctComplete", "linkedUnit", "linkedTotalQty",
    "linkedActualQty", "linkedPctQty", "linkedActualStart", "linkedActualEnd",
]
SCURVE_FILES = {"master": "master_tasks.csv", "baseline": "baseline_daily.csv", "planned": "planned_daily.csv",
                "actual": "actual_daily.csv", "join": "join_lap_plan.csv"}


def _clean(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()


def scurve_master(rows: list[dict], data: dict) -> list[dict]:
    cfg = data.get("scurve") or {}
    wf = cfg.get("weightField", "Weightage")
    gf, pf = cfg.get("groupField", "S Curve"), cfg.get("phaseField", "Construction Phase")
    dw = cfg.get("defaultWeight")  # weightage of a task with no weightage value (JUI02: 1); unset = 0
    sub_alias = data.get("subtradeAliases") or {}
    lap_field = data.get("lapField", "LAP Plan")
    loc_cfg = data.get("location") or {}
    blank = data.get("noGroup", "Unassigned")
    latest: dict[str, dict] = {}
    for r in rows:
        if (data.get("excludeParents", True) and r.get("parent") is True) or not r.get("guid"):
            continue
        seen = latest.get(r["guid"])
        if seen is None or (parse_dt(r.get("historyDateTime")) or datetime.min) > (parse_dt(seen.get("historyDateTime")) or datetime.min):
            latest[r["guid"]] = r
    out = []
    for r in latest.values():
        cf = r.get("customField") or {}
        area, sub = split_location(r.get("location"), loc_cfg)
        jkey = (area, sub)  # the join with the quantity project keeps its own area / sub-location split
        if cfg.get("location"):  # data.scurve.location: area = the Building custom field, sub-location = next location level
            area, sub = location_parts(r.get("location"), {**loc_cfg, **cfg["location"]}, cf)
        subtrade = clean_label(subtrade_raw(r, data), sub_alias)
        lap = _clean(cf.get(lap_field))
        w = num(cf.get(wf)) if dw is None or str(cf.get(wf) or "").strip() else num(dw)
        pc = max(0.0, min(100.0, num(r.get("percentComplete"))))
        t = {k: r.get(k) for k in SCURVE_COLUMNS if k in r}
        for k in ("baselineStartDate", "baselineEndDate", "plannedStartDate", "plannedEndDate", "actualStartDate", "actualEndDate"):
            t[k] = _iso(parse_date(r.get(k)))
        t.update({
            "area": area, "subLocation": sub, "subtrade": subtrade or None, "lapPlan": lap or None,
            "joinKey": join_key(*jkey, subtrade, lap),
            "sCurveGroup": _clean(cf.get(gf)) or blank, "constructionPhase": _clean(cf.get(pf)) or blank,
            "weightage": w, "percentComplete": pc, "earnedWeightage": w * pc / 100,
            "critical": critical_flag(cf, data),
        })
        out.append(t)
    out.sort(key=lambda t: (t["baselineStartDate"] or "9", str(t.get("taskId") or "")))
    return out


def scurve_actual_window(t: dict, today: date) -> tuple[date, date] | None:
    """actual start..actual end, or actual start..today while the task has no actual end."""
    if not t.get("actualStartDate"):
        return None
    s = date.fromisoformat(t["actualStartDate"])
    e = date.fromisoformat(t["actualEndDate"]) if t.get("actualEndDate") else today
    return s, max(s, e)


def _spread_w(t: dict, start: date, end: date, w: float, key: str) -> list[dict]:
    days = (end - start).days + 1
    base = {k: t.get(k) for k in SCURVE_DAY_COLUMNS if k != "date"}
    return [{"date": (start + timedelta(i)).isoformat(), **base, key: w / days} for i in range(days)]


def scurve_baseline_days(master: list[dict]) -> list[dict]:
    out = []
    for t in master:
        if t["weightage"] > 0 and t.get("baselineStartDate") and t.get("baselineEndDate"):
            s, e = date.fromisoformat(t["baselineStartDate"]), date.fromisoformat(t["baselineEndDate"])
            out += _spread_w(t, s, max(s, e), t["weightage"], "baselineWeightage")
    return out


def scurve_planned_days(master: list[dict]) -> list[dict]:
    out = []
    for t in master:
        if t["weightage"] > 0 and t.get("plannedStartDate") and t.get("plannedEndDate"):
            s, e = date.fromisoformat(t["plannedStartDate"]), date.fromisoformat(t["plannedEndDate"])
            out += _spread_w(t, s, max(s, e), t["weightage"], "plannedWeightage")
    return out


def scurve_actual_days(master: list[dict], today: date) -> list[dict]:
    out = []
    for t in master:
        w = scurve_actual_window(t, today)
        if t["earnedWeightage"] > 0 and w:
            out += _spread_w(t, w[0], w[1], t["earnedWeightage"], "earnedWeightage")
    return out


def join_masters(master: list[dict], linked: list[dict] | None) -> list[dict]:
    """Full outer join on joinKey, each side summed per key. match = both / master only / linked only."""
    m2: dict[str, dict] = {}
    for t in master:
        k = t.get("joinKey")
        if not k:
            continue
        g = m2.setdefault(k, {"area": t["area"], "subLocation": t["subLocation"], "subtrade": t["subtrade"], "lapPlan": t["lapPlan"],
                              "masterTasks": 0, "masterCritical": 0, "weightage": 0.0, "earnedWeightage": 0.0, "baselineStart": None, "baselineEnd": None,
                              "masterActualStart": None, "masterActualEnd": None})
        g["masterTasks"] += 1
        g["masterCritical"] += t.get("critical") == "Yes"
        g["weightage"] += t["weightage"]
        g["earnedWeightage"] += t["earnedWeightage"]
        for f, v, pick in (("baselineStart", t.get("baselineStartDate"), min), ("baselineEnd", t.get("baselineEndDate"), max),
                           ("masterActualStart", t.get("actualStartDate"), min), ("masterActualEnd", t.get("actualEndDate"), max)):
            if v:
                g[f] = pick(g[f], v) if g[f] else v
    m1: dict[str, dict] = {}
    for t in linked or []:
        k = t.get("joinKey")
        if not k:
            continue
        g = m1.setdefault(k, {"area": t["area"], "subLocation": t["subLocation"], "subtrade": t["subtrade"], "lapPlan": t["lapPlan"],
                              "linkedActivities": 0, "linkedComplete": 0, "units": set(), "linkedTotalQty": 0.0,
                              "linkedActualQty": 0.0, "linkedActualStart": None, "linkedActualEnd": None})
        g["linkedActivities"] += 1
        g["linkedComplete"] += t.get("status") == "Complete"
        g["units"].add(t.get("unit"))
        g["linkedTotalQty"] += t["totalQuantity"]
        g["linkedActualQty"] += t["actualQuantity"]
        if t.get("actualStartDate"):
            g["linkedActualStart"] = min(g["linkedActualStart"] or "9", t["actualStartDate"])
        if t.get("actualEndDate"):
            g["linkedActualEnd"] = max(g["linkedActualEnd"] or "", t["actualEndDate"])
    out = []
    for k in sorted(set(m2) | set(m1)):
        a, b = m2.get(k), m1.get(k)
        row = {"joinKey": k, "match": "both" if a and b else "master only" if a else "linked only"}
        row.update({f: (a or b)[f] for f in ("area", "subLocation", "subtrade", "lapPlan")})
        if a:
            row.update({f: v for f, v in a.items() if f not in ("area", "subLocation", "subtrade", "lapPlan")})
            row["masterPctEarned"] = 100 * a["earnedWeightage"] / a["weightage"] if a["weightage"] else None
        if b:
            one_unit = len(b["units"]) == 1
            row.update({
                "linkedActivities": b["linkedActivities"], "linkedComplete": b["linkedComplete"],
                "linkedPctComplete": 100 * b["linkedComplete"] / b["linkedActivities"],
                "linkedUnit": next(iter(b["units"])) if one_unit else "mixed",
                # quantities only add up within one unit
                "linkedTotalQty": b["linkedTotalQty"] if one_unit else None,
                "linkedActualQty": b["linkedActualQty"] if one_unit else None,
                "linkedPctQty": 100 * b["linkedActualQty"] / b["linkedTotalQty"] if one_unit and b["linkedTotalQty"] else None,
                "linkedActualStart": b["linkedActualStart"],
                "linkedActualEnd": b["linkedActualEnd"] if b["linkedComplete"] == b["linkedActivities"] else None,
            })
        out.append(row)
    return out


def build_scurve_tables(rows: list[dict], data: dict, today: date, linked: list[dict] | None) -> dict:
    master = scurve_master(rows, data)
    return {"master": master, "baseline": scurve_baseline_days(master), "planned": scurve_planned_days(master),
            "actual": scurve_actual_days(master, today),
            "join": join_masters(master, linked), "linked": linked is not None}


def write_scurve_tables(tables: dict, out_dir: str, published_dir: str | None = None) -> None:
    specs = (("master", SCURVE_COLUMNS), ("baseline", SCURVE_DAY_COLUMNS + ["baselineWeightage"]),
             ("planned", SCURVE_DAY_COLUMNS + ["plannedWeightage"]),
             ("actual", SCURVE_DAY_COLUMNS + ["earnedWeightage"]), ("join", JOIN_COLUMNS))
    for d in (out_dir, published_dir):
        if d:
            for name, cols in specs:
                _write_csv(os.path.join(d, SCURVE_FILES[name]), tables[name], cols)


# ============================================================================= WBS page
# The whole master schedule as a tree (project.json display.wbs): EVERY activity, parents
# included, one row per guid (latest history event), hung under its immediate parent by
# parentGUID. A row whose parentGUID is blank or not in the feed is a root. Siblings are ordered by
# planned start (else baseline start), then WBS code, then name. The page rolls parents up itself
# (child status counts, earliest start / latest finish).

WBS_DATES = ("baselineStartDate", "baselineEndDate", "plannedStartDate", "plannedEndDate", "actualStartDate", "actualEndDate")
WBS_EPOCH = date(2000, 1, 1)
WBS_NODE = ["parentRow", "level", "isParent", "taskName", "wbsId", "taskId", "status", "percentComplete", "taskType",
            *WBS_DATES, "location", "trade", "owner"]
WBS_STRINGS = ("status", "taskType", "location", "trade", "owner")


def _natural(s) -> list:
    return [(0, int(x), "") if x.isdigit() else (1, 0, x.lower()) for x in re.split(r"(\d+)", str(s or "")) if x]


def latest_rows(rows: list[dict]) -> dict:
    """{guid: the feed row with the latest historyDateTime} (the feed repeats a task once per history event)."""
    latest: dict[str, dict] = {}
    for r in rows:
        g = r.get("guid")
        if not g:
            continue
        seen = latest.get(g)
        if seen is None or (parse_dt(r.get("historyDateTime")) or datetime.min) > (parse_dt(seen.get("historyDateTime")) or datetime.min):
            latest[g] = r
    return latest


def wbs_tree(rows: list[dict]) -> dict:
    """{"nodes": [[...WBS_NODE]] in tree (depth-first) order, "strings": {field: [values]}}.
    Dates are days since WBS_EPOCH; status, taskType, location, trade and owner are indexes into
    strings (-1 = blank); parentRow is the parent's row index (-1 = root). No guid leaves here."""
    latest = latest_rows(rows)
    kids: dict[str, list] = {}
    roots = []
    for g, r in latest.items():
        p = r.get("parentGUID")
        (kids.setdefault(p, []) if p and p != g and p in latest else roots).append(g)

    def order(g):
        r = latest[g]
        d = parse_date(r.get("plannedStartDate")) or parse_date(r.get("baselineStartDate"))
        return (d or date.max, _natural(r.get("wbsId")), _natural(r.get("taskName")))

    strings = {k: [] for k in WBS_STRINGS}
    index = {k: {} for k in WBS_STRINGS}

    def ref(kind, v):
        v = _clean(v)
        if not v:
            return -1
        if v not in index[kind]:
            index[kind][v] = len(strings[kind])
            strings[kind].append(v)
        return index[kind][v]

    def day(v):
        d = parse_date(v)
        return (d - WBS_EPOCH).days if d else None

    nodes, placed, crit = [], set(), []
    pending = sorted(roots, key=order)
    # a parent loop (never seen in practice) leaves guids unreachable from a root: they become roots
    while pending:
        stack = [(g, -1, 0) for g in reversed(pending)]
        while stack:
            g, p, lv = stack.pop()
            if g in placed:
                continue
            placed.add(g)
            r, i = latest[g], len(nodes)
            nodes.append([p, lv, 1 if (r.get("parent") is True or g in kids) else 0, _clean(r.get("taskName")),
                          _clean(r.get("wbsId")), _clean(r.get("taskId")), ref("status", r.get("status")),
                          round(max(0.0, min(100.0, num(r.get("percentComplete")))), 1), ref("taskType", r.get("taskType")),
                          *[day(r.get(k)) for k in WBS_DATES],
                          ref("location", r.get("location")), ref("trade", r.get("trade")), ref("owner", r.get("owner"))])
            crit.append(critical_flag(r.get("customField"), {}))
            stack += [(c, i, lv + 1) for c in sorted(kids.get(g, []), key=order, reverse=True)]
        pending = sorted((g for g in latest if g not in placed), key=order)[:1]
    return {"epoch": WBS_EPOCH.isoformat(), "columns": WBS_NODE, "strings": strings, "nodes": nodes, "critical": crit}


def wbs_csv_rows(tree: dict) -> list[dict]:
    """The tree as Table rows (data/<key>/scurve/wbs_tree.csv): strings and dates spelled out."""
    cols, S = tree["columns"], tree["strings"]
    out = []
    for i, n in enumerate(tree["nodes"]):
        r = dict(zip(cols, n))
        r["row"] = i
        for k in WBS_STRINGS:
            r[k] = S[k][r[k]] if r[k] >= 0 else ""
        for k in WBS_DATES:
            r[k] = (WBS_EPOCH + timedelta(r[k])).isoformat() if r[k] is not None else ""
        out.append(r)
    return out



def wbs_areas(tree: dict, names) -> dict:
    """{taskId: area} for the Progress by area panel: an activity belongs to the area whose name its
    nearest WBS ancestor carries (DC Building, DG Building, ...), whichever branch that ancestor sits in
    (design, construction, facade); names are the areas to look for, matched ignoring case and spaces."""
    want = {" ".join(str(n).split()).lower(): n for n in names if n}
    N, out, area = tree["nodes"], {}, []
    for i, n in enumerate(N):  # depth-first order: a parent comes before its children
        p = n[0]
        own = want.get(" ".join(str(n[3]).split()).lower()) if n[2] else None
        area.append(own or (area[p] if p >= 0 else None))
        if not n[2] and n[5] and area[i]:
            out[str(n[5])] = area[i]
    return out


# ============================================================================= Procurement page
# Stage-wise procurement tracking from one WBS branch (project.json display.procurement, e.g. Core
# and Shell works > Procurement), using the WBS tree above:
#
#   Parts   the branch's child WBS nodes (Material, Specialised Agencies)
#   Items   going down a part, the first WBS node with an activity directly under it is an item
#           (a material or an agency); every activity below it belongs to it (e.g. Post Award)
#   Stage   each activity's stage: the first of display.procurement.stages whose pattern matches
#           its name (RFQ Floating, Pre-bid, ...); none matches = "Other"
#   Finish  actual finish when complete, else the planned finish
#   Overdue not complete and the planned finish is before today
#   Delay   days late against the baseline finish: (actual finish when complete, else the planned
#           finish, or today when that has passed) - baseline finish; negative = early
#
# A cell (item x stage) with several activities: finish = the latest, delay = the largest.

def _proc_activity(tree: dict, i: int, item: int, stage: int, groups: dict, today: date) -> dict:
    """One WBS-tree activity for the procurement pages: status group, dates as ISO, finish, overdue, delay."""
    n, S = tree["nodes"][i], tree["strings"]

    def iso(v):
        return (WBS_EPOCH + timedelta(v)).isoformat() if v is not None else None

    status = S["status"][n[6]] if n[6] >= 0 else ""
    g = groups.get(status, "notStarted")
    done = g == "complete"
    bs, be, ps, pe, ast, ae = (iso(x) for x in n[9:15])
    finish = ae if done and ae else pe
    overdue = not done and bool(pe) and pe < today.isoformat()
    end = max(pe, today.isoformat()) if overdue else finish
    delay = (date.fromisoformat(end) - date.fromisoformat(be)).days if end and be else None
    return {"item": item, "stage": stage, "name": n[3], "taskId": n[5], "status": status, "group": g,
            "pct": n[7], "baselineStart": bs, "baselineFinish": be, "plannedStart": ps, "plannedFinish": pe,
            "actualStart": ast, "actualFinish": ae, "finish": finish, "overdue": overdue, "delay": delay,
            "wbs": n[4], "critical": (tree.get("critical") or [None] * (i + 1))[i], **{k: (S[k][n[j]] if n[j] >= 0 else "") for k, j in (("location", 15), ("trade", 16), ("owner", 17))}}


def _proc_cells(items: list[dict], acts: list[dict]) -> None:
    """Each item's cells (one per stage: counts, latest finish and baseline finish, largest delay) and totals."""
    by: dict[int, list] = {}
    for a in acts:
        by.setdefault(a["item"], []).append(a)
    for k, it in enumerate(items):
        mine = by.get(k, [])
        cells = {}
        for a in mine:
            c = cells.setdefault(a["stage"], {"n": 0, "done": 0, "started": 0, "overdue": 0, "finish": None, "baseline": None, "delay": None})
            c["n"] += 1
            c["done"] += a["group"] == "complete"
            c["started"] += a["group"] == "started"
            c["overdue"] += a["overdue"]
            c["finish"] = max(filter(None, (c["finish"], a["finish"])), default=None)
            c["baseline"] = max(filter(None, (c["baseline"], a["baselineFinish"])), default=None)
            c["delay"] = max(filter(lambda v: v is not None, (c["delay"], a["delay"])), default=None)
        it["cells"] = {str(s): c for s, c in sorted(cells.items())}
        it["n"], it["done"] = len(mine), sum(a["group"] == "complete" for a in mine)
        it["overdue"] = sum(a["overdue"] for a in mine)
        it["finish"] = max((a["finish"] for a in mine if a["finish"]), default=None)
        it["delay"] = max((a["delay"] for a in mine if a["delay"] is not None), default=None)


def procurement(tree: dict, data: dict, today: date) -> dict | None:
    cfg = data.get("procurement") or {}
    path = [re.compile(p, re.I) for p in cfg.get("path") or []]
    if not path:
        return None
    N, S = tree["nodes"], tree["strings"]
    kids: dict[int, list] = {}
    for i, n in enumerate(N):
        kids.setdefault(n[0], []).append(i)
    # the branch: a node matching path[0] anywhere, then a child matching each next step
    root = next((i for i, n in enumerate(N) if n[2] and path[0].search(n[3])), None)
    for rx in path[1:]:
        root = None if root is None else next((c for c in kids.get(root, []) if N[c][2] and rx.search(N[c][3])), None)
    if root is None:
        return None
    for k in kids:  # this page follows WBS code order (Material 1.1 before Specialised Agencies 1.2)
        kids[k] = sorted(kids[k], key=lambda c: _natural(N[c][4]))
    stages = [(s[0], re.compile(s[1], re.I)) for s in cfg.get("stages") or []]
    labels = [s[0] for s in stages] + ["Other"]
    groups = data.get("statusGroups") or {}

    def leaves(i):
        out = []
        for c in kids.get(i, []):
            out += leaves(c) if N[c][2] else [c]
        return out

    acts, items = [], []

    def activity(i, item):
        st = next((k for k, (_, rx) in enumerate(stages) if rx.search(N[i][3])), len(stages))
        acts.append(_proc_activity(tree, i, item, st, groups, today))

    def walk(i, part, trail):
        if any(not N[c][2] for c in kids.get(i, [])):
            k = len(items)
            items.append({"part": part, "group": " › ".join(trail[:-1]), "name": N[i][3], "wbs": N[i][4]})
            for a in leaves(i):
                activity(a, k)
            return
        for c in kids.get(i, []):
            if N[c][2]:
                walk(c, part, trail + [N[c][3]])

    parts = [N[c][3] for c in kids.get(root, []) if N[c][2]]
    for c in kids.get(root, []):
        if N[c][2]:
            walk(c, N[c][3], [])
    _proc_cells(items, acts)
    return {"title": cfg.get("title") or N[root][3], "branch": N[root][3], "parts": parts, "stages": labels,
            "items": items, "activities": acts, "today": today.isoformat()}


PROCUREMENT_COLUMNS = ["part", "group", "item", "stage", "wbs", "taskId", "name", "status", "pct", "baselineStart", "baselineFinish",
                       "plannedStart", "plannedFinish", "actualStart", "actualFinish", "finish", "overdue", "delay", "location", "trade", "owner"]


def procurement_csv_rows(p: dict) -> list[dict]:
    return [{**a, "part": p["items"][a["item"]]["part"], "group": p["items"][a["item"]]["group"],
             "item": p["items"][a["item"]]["name"], "stage": p["stages"][a["stage"]]} for a in p["activities"]]


# ============================================================================= 4D viewer page
# The VisiLean 4D link viewer (project.json display.fourD; made by the visilean-4d-link skill) is
# published as it is, except its embedded task list: each row [ActivityID, title, plannedStartDay,
# plannedEndDay, API status] (days since 1970) is refreshed from the master schedule, matched on the
# activity code (the WBS tree's wbsId). The element <-> activity links stay as the skill made them.

FOURD_API_STATUS = {
    "not ready": "NOT_READY", "ready": "READY", "forced ready": "OVERRIDDEN_READY", "force ready": "OVERRIDDEN_READY",
    "started": "STARTED", "complete": "COMPLETE", "completed": "COMPLETE", "not committed": "UNPLANNED",
    "milestone started": "START_MILESTONE_STARTED", "milestone completed": "END_MILESTONE_COMPLETED",
    "milestone at under review": "END_MILESTONE_UNDER_REVIEW", "quality checked": "QUALITY_CHECKED_COMPLETE",
    "stopped": "STOPPED", "alert": "WARNING", "warning": "WARNING",
}
_FOURD_DATA = re.compile(r'(<script type="application/json" id="vl-data">)(.*?)(</script>)', re.S)


# Colour changes to the published copy (the source file stays as the skill made it), each an exact
# text replacement expected `count` times; one that no longer matches a new viewer is skipped and
# reported, and that viewer is published as it is.
#   Status mode: an element rolled up to Not Ready whose planned finish is still ahead (not due yet)
#   is grey, the colour "Not linked" had; "Not linked" turns a lighter grey.
FOURD_PATCHES = [
    ("not-linked colour (light)", "--m-unlinked:#a7b2ba;", "--m-unlinked:#dde2e6; --m-notdue:#a7b2ba;", 1),
    ("not-linked colour (dark)", "--m-unlinked:#5d6a74;", "--m-unlinked:#8a959e; --m-notdue:#5d6a74;", 2),
    ("not ready, not due yet",
     '      if (!eVS[i]) return ["unl", "Not linked", "--m-unlinked"];\n',
     '      if (!eVS[i]) return ["unl", "Not linked", "--m-unlinked"];\n'
     '      if (eVS[i] === "notready" && eHas[i] && eEnd[i] > today) return ["nrf", "Not Ready \\u00b7 not due yet", "--m-notdue"];\n', 1),
    # no "Not linked" entry in the legend (its elements still show, in light grey)
    ("legend order", 'status: [...VS_ORDER, "unl"]',
     'status: VS_ORDER.flatMap(k => k === "notready" ? [k, "nrf"] : [k])', 1),
    ("plan legend", 'plan: ["dn", "ip", "ns", "unl"]', 'plan: ["dn", "ip", "ns"]', 1),
    # the Overview card's area filter (fourd-embed.js "vl4d-area"): window.vlArea([building or module
    # names]) keeps the elements whose building or module is listed; [] shows the whole model again
    ("area filter",
     "function inFilter(i) {\n",
     "window.vlArea = list => { st.area = list && list.length ? new Set(list) : null; render(); fit(); };\n"
     "function inFilter(i) {\n"
     "  if (st.area && !st.area.has(dict.b[at(i, 0)]) && !st.area.has(dict.m[at(i, 1)])) return false;\n", 1),
    # elements with no linked activity (and, in the 4D plan, none with planned dates) are not drawn at
    # all, not even as ghosts, in any colour mode; they are left out of the counts and the camera fit
    ("hide not linked",
     "    const [key, label, v] = category(i);\n    if (!counts.has(key))",
     "    const [key, label, v] = category(i);\n"
     "    if (!eVS[i] || key === \"unl\") { setM(solid, i, false); setM(ghost, i, false); continue; }\n"
     "    if (!counts.has(key))", 1),
    # Baseline / Planned / Actual colour modes: the 4D plan's not started / in progress / completed on the
    # slider date, from the baseline, planned or actual dates; and no right panel until an element is selected
    ("baseline and actual modes", '<button data-m="plan" aria-pressed="true">4D plan</button>',
     '<button data-m="base">Baseline</button><button data-m="plan" aria-pressed="true">Planned</button><button data-m="act">Actual</button>', 1),
    ("no right panel", 'function drawerIntro() {\n  $("drawer").innerHTML = `<div class="sec"><span class="eyebrow">How to check</span>\n    <p class="hint" style="font-size:13px;color:var(--ink)">Select an element to see its link properties and the VisiLean activities it belongs to. Select an activity to isolate every element linked to it.</p>\n    <p class="hint">Use <b>4D plan</b> with the date slider to watch the structure build in schedule order, and <b>Status</b> to compare against what site has reported.</p>\n    <p class="hint">Elements are drawn as their bounding boxes, so curved and sloping members look blocky. ${D.meta.skipped} site-wide sheets are not drawn.</p></div>`;\n}\n', '// baseline / actual window of each element from its activities (tasks [.., bs, be, as, ae]); actual\n// finish only once every linked activity has one. The slider also spans the baseline dates.\nconst eBS = new Int32Array(N), eBE = new Int32Array(N), eAS = new Int32Array(N), eAE = new Int32Array(N);\nfor (let i = 0; i < N; i++) {\n  const ts = D.wpTasks[at(i, 5)] || []; let bs = 0, be = 0, as = 0, ae = 0, all = ts.length > 0;\n  for (const t of ts) { const T = D.tasks[t];\n    if (T[5] && (!bs || T[5] < bs)) bs = T[5]; if (T[6] && T[6] > be) be = T[6];\n    if (T[7] && (!as || T[7] < as)) as = T[7]; if (T[8]) { if (T[8] > ae) ae = T[8]; } else all = false; }\n  eBS[i] = bs; eBE[i] = be; eAS[i] = as; eAE[i] = all ? ae : 0;\n  if (eHas[i] && bs) dMin = Math.min(dMin, bs); if (eHas[i] && be) dMax = Math.max(dMax, be);\n}\n// no element selected: no right panel, the model takes its width\nfunction drawerIntro() { $("drawer").textContent = ""; document.documentElement.classList.add("vl-nosel"); }\n', 1),
    ("baseline and actual states", '  const k = m === "module" ? 1 : m === "level" ? 3 : m === "group" ? 4 : 6;\n', '  if (m === "base" || m === "act") {        // the same three states as the 4D plan, on baseline or actual dates\n    if (!eHas[i]) return ["unl", "Not linked", "--m-unlinked"];\n    const w = m === "base" ? " (baseline)" : " (actual)";\n    if (m === "base") {\n      if (!eBS[i] || st.date < eBS[i]) return ["ns", "Not started" + w, null];\n      if (st.date <= eBE[i]) return ["ip", "In progress" + w, "--vl-start"];\n      return ["dn", "Completed" + w, "--vl-completed"];\n    }\n    const d = Math.min(st.date, today);         // nothing is actual after today\n    if (eAE[i] && eAE[i] < d) return ["dn", "Completed" + w, "--vl-completed"];\n    const started = eAS[i] && eAS[i] <= d;      // delayed: not finished though its planned finish has passed, or not started though its planned start has\n    if (eEnd[i] < d || (!started && eStart[i] < d)) return ["dl", "Delayed (behind plan)", "--m-delay"];\n    if (started) return ["ip", "In progress" + w, "--vl-start"];\n    return ["ns", "Not started" + w, null];\n  }\n  const k = m === "module" ? 1 : m === "level" ? 3 : m === "group" ? 4 : 6;\n', 1),
    ("baseline and actual legend", 'plan: ["dn", "ip", "ns"]', 'plan: ["dn", "ip", "ns"], base: ["dn", "ip", "ns"], act: ["dn", "dl", "ip", "ns"]', 1),
    ("delay colour", "--m-ghost:#9aa6b0;", "--m-ghost:#9aa6b0; --m-delay:#FF7261;", 1),
    ("baseline and actual colours", '(st.mode !== "plan" && st.mode !== "status" && st.mode !== "link")',
     '!["plan", "base", "act", "status", "link"].includes(st.mode)', 1),
    ("baseline and actual date hint", '  $("dateSec").style.opacity = (st.mode === "plan" || st.mode === "status") ? 1 : .45;\n  $("dateHint").textContent = st.mode === "status" ? "Colours show each element\'s VisiLean status on the snapshot date, rolled up from its linked activities. The slider only changes the activity list."\n    : "Elements build up as their linked activities reach their planned finish.";\n', '  $("dateSec").style.opacity = ["plan", "base", "act", "status"].includes(st.mode) ? 1 : .45;\n  $("dateHint").textContent = st.mode === "status" ? "Colours show each element\'s VisiLean status on the snapshot date, rolled up from its linked activities. The slider only changes the activity list."\n    : st.mode === "base" ? "Elements build up as their linked activities reach their baseline finish."\n    : st.mode === "act" ? "Elements build up as their linked activities actually start and finish (nothing after today)."\n    : "Elements build up as their linked activities reach their planned finish.";\n', 1),
    ("play keeps baseline / actual", 'if (st.mode !== "plan") $("mode")', 'if (!["plan", "base", "act"].includes(st.mode)) $("mode")', 1),
    ("panel only when selected", '  st.sel = i; const dr = $("drawer");\n',
     '  st.sel = i; const dr = $("drawer"); document.documentElement.classList.toggle("vl-nosel", i < 0);\n', 1),
    ("panel only when selected (css)", '[hidden]{display:none!important}\n',
     '[hidden]{display:none!important}\n.vl-nosel .drawer-wrap{display:none}\n@media (min-width:1101px){.vl-nosel .main{grid-template-columns:300px minmax(0,1fr)}}\n', 1),
    ("element baseline and actual windows",
     '      <dt>Plan window</dt><dd>${eHas[i] ? `${fmt(eStart[i])} \u2192 ${fmt(eEnd[i])}` : "\u2014"}</dd>\n',
     '      <dt>Baseline</dt><dd>${eBS[i] ? `${fmt(eBS[i])} \u2192 ${fmt(eBE[i])}` : "\u2014"}</dd>\n'
     '      <dt>Plan window</dt><dd>${eHas[i] ? `${fmt(eStart[i])} \u2192 ${fmt(eEnd[i])}` : "\u2014"}</dd>\n'
     '      <dt>Actual</dt><dd>${eAS[i] ? `${fmt(eAS[i])} \u2192 ${eAE[i] ? fmt(eAE[i]) : "in progress"}` : "not started"}</dd>\n', 1),
    # zoom: our own smooth wheel zoom towards the element under the pointer (OrbitControls' zoom steps,
    # and its zoomToCursor shrinks the orbit radius to nothing, after which turning spins in place);
    # turning pivots at the depth of what is under the pointer; the near plane follows the zoom (fit()
    # sets it once, so close elements were cut away when zoomed in)
    ("smooth zoom", "(function loop() { controls.update();",
     "controls.enableZoom = false;\n"
     "const zHit = (cx, cy) => { const r = canvas.getBoundingClientRect(); mouse.set((cx - r.left) / r.width * 2 - 1, -(cy - r.top) / r.height * 2 + 1);\n"
     "  ray.setFromCamera(mouse, camera); const h = ray.intersectObject(solid)[0]; return h ? h.point.clone() : null; };\n"
     "const retarget = p => { if (!p) return; const f = camera.getWorldDirection(new THREE.Vector3()), d = p.clone().sub(camera.position).dot(f);\n"
     "  if (d > .5) controls.target.copy(camera.position).addScaledVector(f, d); };\n"
     "let zGoal = 0, zP = null, zLast = 0, zAt = [0, 0], zT = 0;\n"
     "canvas.addEventListener(\"wheel\", e => {\n"
     "  e.preventDefault();\n"
     "  const now = performance.now();\n"
     "  if (!zP || now - zLast > 250 || Math.hypot(e.clientX - zAt[0], e.clientY - zAt[1]) > 6) {\n"
     "    zP = zHit(e.clientX, e.clientY) || ray.ray.at(camera.position.distanceTo(controls.target), new THREE.Vector3());\n"
     "    retarget(zP); zAt = [e.clientX, e.clientY];\n"
     "  }\n"
     "  zLast = now;\n"
     "  const dy = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);\n"
     "  zGoal = Math.max(-3, Math.min(3, zGoal + Math.max(-300, Math.min(300, dy)) * .0015));\n"
     "}, { passive: false });\n"
     "canvas.addEventListener(\"pointerdown\", e => { zGoal = 0; if (e.button === 0 && !e.shiftKey && !e.ctrlKey) retarget(zHit(e.clientX, e.clientY)); });\n"
     "function zoomStep() {\n"
     "  const now = performance.now(), dt = zT ? Math.min(100, now - zT) : 16; zT = now;  // by time, not frames\n"
     "  if (!zGoal || !zP) { zT = 0; return; }\n"
     "  const s = Math.abs(zGoal) < .002 ? zGoal : zGoal * (1 - Math.exp(-dt / 70)); zGoal -= s;\n"
     "  const d = camera.position.distanceTo(zP); let k = Math.exp(s);\n"
     "  if (d * k < .5) { k = .5 / d; zGoal = 0; } else if (d * k > camera.far / 3) { k = camera.far / 3 / d; zGoal = 0; }  // 0.5 m from the point, a third of the far plane\n"
     "  camera.position.sub(zP).multiplyScalar(k).add(zP); controls.target.sub(zP).multiplyScalar(k).add(zP);\n"
     "}\n"
     "(function loop() { zoomStep(); controls.update(); { const n = Math.max(.05, camera.position.distanceTo(controls.target) / 400);"
     " if (Math.abs(n - camera.near) > n * .1) { camera.near = n; camera.updateProjectionMatrix(); } }", 1),
]


def fourd_patch(html: str) -> tuple[str, list[str]]:
    """The viewer with FOURD_PATCHES applied; and the names of those that did not match."""
    skipped = []
    for name, old, new, count in FOURD_PATCHES:
        if html.count(old) != count:
            skipped.append(name)
            continue
        html = html.replace(old, new)
    return html, skipped


# Activities without an external ID (wbsId) are linked by name. The schedule split some activities into
# one per element, named by its mark and with no external ID (DC1-2F-C70 under the WBS node
# "2F-DC1 - Concreting works - Columns", GIS-2F-C12-1st Lift, DC1A-3F-LW4 ...). Such an activity is
# matched to the viewer's activity whose title equals its own name or, failing that, its parent WBS
# node's name; it then links to that activity's elements, narrowed to the elements whose Revit Mark is
# the one in its name (element_marks.json, from build/fourd_marks.py). An activity whose name has a mark
# that none of those elements carry is left unlinked, rather than linked to the whole set. The elements
# it links to get their own work package (the original name + " · " + mark) holding the original
# activities plus the new ones, less the original activities the schedule no longer has (replaced).
FOURD_MARK = re.compile(r"(?:^|-)((?:C|LW|SW|PB|GB|FC|B|F)\d+[A-Z]?)(?=-|$)", re.I)


def _fourd_name_links(d: dict, tree: dict, marks: dict, missing_ids: set, ps_i: int, pe_i: int, epoch: int) -> dict:
    N, S = tree["nodes"], tree["strings"]
    norm = lambda v: re.sub(r"\s+", " ", str(v or "")).strip().lower()
    tasks, A = d["tasks"], 10
    n_el = d["meta"]["count"]
    by_title: dict[str, list[int]] = {}
    for ti, t in enumerate(tasks):
        by_title.setdefault(norm(t[1]), []).append(ti)
    els_of_task: dict[int, list[int]] = {}  # viewer activity -> its elements
    for i in range(n_el):
        for ti in d["wpTasks"][d["attr"][i * A + 5]] or []:
            els_of_task.setdefault(ti, []).append(i)
    stale = {ti for ti, t in enumerate(tasks) if t[0] in missing_ids}
    added: dict[int, list[int]] = {}  # element -> new activity rows
    replaced: dict[int, set] = {}     # element -> original activities its new ones stand for
    linked = unmatched = nomark = 0
    names = []
    for n in N:
        if n[2] or str(n[4] or "").strip():
            continue  # a WBS node, or an activity with an external ID (matched by ID above)
        own = norm(n[3])
        parent = norm(N[n[0]][3]) if n[0] is not None and n[0] >= 0 else ""
        base = by_title.get(own) or by_title.get(parent)
        if not base:
            unmatched += 1
            continue
        els = sorted({e for ti in base for e in els_of_task.get(ti, [])})
        mk = FOURD_MARK.findall(str(n[3] or ""))
        if mk:
            want = mk[-1].upper()
            els = [e for e in els if (marks.get(d["guid"][e]) or "").upper() == want]
            if not els:
                nomark += 1
                continue
        status = FOURD_API_STATUS.get((S["status"][n[6]] if n[6] >= 0 else "").strip().lower(), "NOT_READY")
        tasks.append(["#" + str(n[5]), n[3], n[ps_i] + epoch if n[ps_i] is not None else None,
                      n[pe_i] + epoch if n[pe_i] is not None else None, status])
        new = len(tasks) - 1
        for e in els:
            added.setdefault(e, []).append(new)
            replaced.setdefault(e, set()).update(base)
        linked += 1
        names.append(n[3])
    # elements with new activities move to their own work package (one per original package + mark)
    W = d["dict"]["w"]
    split: dict[tuple, int] = {}
    for e, new in added.items():
        w0 = d["attr"][e * A + 5]
        key = (w0, tuple(sorted(new)))
        if key not in split:
            mk = marks.get(d["guid"][e]) or ""
            keep = [ti for ti in d["wpTasks"][w0] or [] if not (ti in stale and ti in replaced[e])]
            W.append((W[w0] or "") + (" · " + mk if mk else ""))
            d["wpTasks"].append(keep + sorted(new))
            split[key] = len(W) - 1
        d["attr"][e * A + 5] = split[key]
    return {"nameLinked": linked, "nameUnmatched": unmatched, "nameNoMark": nomark, "nameElements": len(added)}


def fourd_refresh(html: str, tree: dict, snapshot: str, marks: dict | None = None) -> tuple[str, dict]:
    """The viewer with its task list refreshed from the WBS tree, and the activities without an external
    ID linked by name (marks: element GlobalId -> Mark); and counts for the log and the page."""
    m = _FOURD_DATA.search(html)
    if not m:
        raise ValueError("4D viewer: no vl-data block")
    d = json.loads(m.group(2))
    N, S = tree["nodes"], tree["strings"]
    by = {n[4]: n for n in N if not n[2] and n[4]}
    epoch = (WBS_EPOCH - date(1970, 1, 1)).days
    ps_i, pe_i = 9 + WBS_DATES.index("plannedStartDate"), 9 + WBS_DATES.index("plannedEndDate")
    updated = changed = 0
    missing = []
    for t in d.get("tasks") or []:
        n = by.get(t[0])
        if n is None:
            missing.append(t[0])
            continue
        status = FOURD_API_STATUS.get((S["status"][n[6]] if n[6] >= 0 else "").strip().lower(), t[4])
        changed += status != t[4]
        t[1] = n[3] or t[1]
        t[2] = n[ps_i] + epoch if n[ps_i] is not None else None
        t[3] = n[pe_i] + epoch if n[pe_i] is not None else None
        t[4] = status
        updated += 1
    d["meta"]["snapshot"] = snapshot
    n_tasks = len(d.get("tasks") or [])  # the viewer's own activities, before the name links add theirs
    names = _fourd_name_links(d, tree, marks or {}, set(missing), ps_i, pe_i, epoch)
    # every activity (the viewer's own and the name-linked ones) also gets its baseline and actual
    # days, for the Baseline and Actual colour modes: [.., status, bs, be, as, ae]
    by_any = {**{("#" + str(n[5])): n for n in N if not n[2]}, **by}
    for t in d.get("tasks") or []:
        n = by_any.get(t[0])
        del t[5:]
        t.extend([(n[9 + WBS_DATES.index(k)] + epoch if n is not None and n[9 + WBS_DATES.index(k)] is not None else None)
                  for k in ("baselineStartDate", "baselineEndDate", "actualStartDate", "actualEndDate")])
    text = json.dumps(d, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    out = html[:m.start(2)] + text + html[m.end(2):]
    return out, {"tasks": n_tasks, "updated": updated, "statusChanged": changed, "missing": missing[:20],
                 "missingCount": len(missing), "elements": d["meta"].get("count"), "snapshot": snapshot, **names}


# ============================================================================= Milestones page
# The project milestones WBS branch (project.json display.milestones, e.g. Project Milestones >
# Core and Shell / Payment Milestones / MEP Fitout Works > Phase-1 > milestone):
#
#   Group     the branch's child WBS node; Sub = any WBS levels between it and the milestone
#   Date      a milestone has one date: its finish, or its start for a start milestone
#             (baseline, forecast = planned, actual)
#   Done      status complete, an actual date, or 100%
#   Slip      days from the baseline date to the actual date (done) or forecast date
#   Status    done = complete; forecast date passed and not done, or slip > delayDays = delayed;
#             slip 1..delayDays = at risk; else on track

def milestones(tree: dict, data: dict, today: date) -> dict | None:
    cfg = data.get("milestones") or {}
    path = [re.compile(p, re.I) for p in cfg.get("path") or []]
    if not path:
        return None
    N, S = tree["nodes"], tree["strings"]
    kids: dict[int, list] = {}
    for i, n in enumerate(N):
        kids.setdefault(n[0], []).append(i)
    root = next((i for i, n in enumerate(N) if n[2] and path[0].search(n[3])), None)
    for rx in path[1:]:
        root = None if root is None else next((c for c in kids.get(root, []) if N[c][2] and rx.search(N[c][3])), None)
    if root is None:
        return None
    for k in kids:
        kids[k] = sorted(kids[k], key=lambda c: _natural(N[c][4]))
    groups_cfg = data.get("statusGroups") or {}
    late = int(cfg.get("delayDays", 14))
    groups, items = [], []

    def walk(nodes, group, trail):
        for c in nodes:
            if N[c][2]:
                walk(kids.get(c, []), group, trail + [N[c][3]])
                continue
            a = _proc_activity(tree, c, 0, 0, groups_cfg, today)
            for k in ("item", "stage"):
                a.pop(k)
            tt = S["taskType"][N[c][8]] if N[c][8] >= 0 else ""
            base = a["baselineFinish"] or a["baselineStart"]
            fc = a["plannedFinish"] or a["plannedStart"]
            act = a["actualFinish"] or a["actualStart"]
            done = a["group"] == "complete" or bool(act) or a["pct"] >= 100
            end = act if done and act else fc
            slip = (date.fromisoformat(end) - date.fromisoformat(base)).days if end and base else None
            overdue = not done and bool(fc) and fc < today.isoformat()
            status = "complete" if done else "delayed" if overdue or (slip or 0) > late else "risk" if (slip or 0) > 0 else "ontrack"
            if group not in groups:
                groups.append(group)
            items.append({**a, "msGroup": group, "sub": " › ".join(trail), "type": tt, "baseline": base,
                          "forecast": fc, "actual": act if done else None, "date": end, "slip": slip, "done": done,
                          "overdue": overdue, "msStatus": status})

    for c in kids.get(root, []):
        if N[c][2]:
            walk(kids.get(c, []), N[c][3], [])
    direct = [c for c in kids.get(root, []) if not N[c][2]]  # milestones straight under the branch
    if direct:
        walk(direct, cfg.get("other") or "Other", [])
    return {"title": cfg.get("title") or N[root][3], "branch": N[root][3], "groups": groups, "delayDays": late,
            "items": items, "today": today.isoformat()}


MILESTONE_COLUMNS = ["msGroup", "sub", "taskId", "name", "type", "status", "msStatus", "baseline", "forecast", "actual", "slip",
                     "overdue", "pct", "wbs", "location", "trade", "owner"]


# ============================================================================= Commissioning page
# Level-wise tracking of the testing & commissioning WBS branch (project.json display.commissioning),
# e.g. Testing and Commissioning > Phase - 1 > L2 Commisioning > Electrical > RMU > RMU-1:
#
#   Phase      the branch's child WBS nodes (GIS, Phase - 1, ...)
#   Level      a phase's child, by the first of display.commissioning.levels whose pattern matches its
#              name (L2 pre-requisites, L2 ... L5 IST); none matches = "Other"
#   Discipline a level's child (Electrical, HVAC, ...); equipment straight under a level = "General"
#   Type       a discipline's child (RMU, ACC- Chillers); its leaves are the equipment (RMU-1, RMU-2)
#              tested at that level. An activity straight under a discipline or level is its own type,
#              named without its "TC-L2 - GIS -" prefix (display.commissioning.strip)
#   Milestones start / end milestone activities (task type) are left out: they are not equipment tests
#
# One row per phase + discipline + type (case ignored), so a type reads across the levels; a cell
# (type x level) is summed like a procurement cell (counts, latest finish, largest delay).

def commissioning(tree: dict, data: dict, today: date) -> dict | None:
    cfg = data.get("commissioning") or {}
    path = [re.compile(p, re.I) for p in cfg.get("path") or []]
    if not path:
        return None
    N = tree["nodes"]
    kids: dict[int, list] = {}
    for i, n in enumerate(N):
        kids.setdefault(n[0], []).append(i)
    def leaves(i):
        out = []
        for c in kids.get(i, []):
            out += leaves(c) if N[c][2] else [c]
        return out

    # the branch: of the nodes matching path[0] (a small security T&C branch can match too), the largest
    roots = [i for i, n in enumerate(N) if n[2] and path[0].search(n[3])]
    root = max(roots, key=lambda i: len(leaves(i)), default=None)
    for rx in path[1:]:
        root = None if root is None else next((c for c in kids.get(root, []) if N[c][2] and rx.search(N[c][3])), None)
    if root is None:
        return None
    for k in kids:
        kids[k] = sorted(kids[k], key=lambda c: _natural(N[c][4]))
    levels = [{k: l.get(k) for k in ("key", "label", "name", "tag")} for l in cfg.get("levels") or []]
    lrx = [re.compile(l["pattern"], re.I) for l in cfg.get("levels") or []]
    strip = re.compile(cfg["strip"], re.I) if cfg.get("strip") else None
    general = cfg.get("general") or "General"
    groups = data.get("statusGroups") or {}

    def level(name):
        return next((k for k, rx in enumerate(lrx) if rx.search(name)), len(levels))

    tokens = re.compile(r"\b(?:PH\s*-?\s*\d+|L\s*-?\s*\d)\b", re.I)

    def clean(name):
        """An activity or node standing as an equipment type: without its prefix and its phase and level
        tags, so "PH-1 L2 Start Electrical" and "PH-1 L3 Start Electrical" share the row "Start Electrical"."""
        s = tokens.sub(" ", strip.sub("", name) if strip else name)
        s = re.sub(r"\s*-\s*(?=-|$)", "", " ".join(s.split())).strip(" -")
        return s or name

    items, index, acts, discs = [], {}, [], []
    S = tree["strings"]
    skipped = 0

    def add(i, phase, disc, typ, wbs, lv):
        nonlocal skipped
        if N[i][8] >= 0 and "milestone" in S["taskType"][N[i][8]].lower():  # start / end milestones are not tests
            skipped += 1
            return
        k = (phase, disc.lower(), typ.lower())
        if k not in index:
            index[k] = len(items)
            items.append({"phase": phase, "disc": disc, "name": typ, "wbs": wbs})
        if disc not in discs:
            discs.append(disc)
        a = _proc_activity(tree, i, index[k], lv, groups, today)
        acts.append(a)

    phases = []
    for ph in kids.get(root, []):
        if not N[ph][2]:  # an activity straight under the branch
            add(ph, general, general, clean(N[ph][3]), N[ph][4], level(N[ph][3]))
            continue
        pn = N[ph][3]
        phases.append(pn)
        for ln in kids.get(ph, []):
            if not N[ln][2]:  # an activity straight under the phase: its level from its own name
                add(ln, pn, general, clean(N[ln][3]), N[ln][4], level(N[ln][3]))
                continue
            lv = level(N[ln][3])
            for d in kids.get(ln, []):
                if not N[d][2]:
                    add(d, pn, general, clean(N[d][3]), N[d][4], lv)
                    continue
                if not any(N[c][2] for c in kids.get(d, [])):  # only activities under it (a floor's pre-requisites, SOO): one type
                    for a in kids.get(d, []):
                        add(a, pn, general, clean(N[d][3]), N[d][4], lv)
                    continue
                for t in kids.get(d, []):
                    if not N[t][2]:
                        add(t, pn, N[d][3], clean(N[t][3]), N[t][4], lv)
                        continue
                    for a in leaves(t):
                        add(a, pn, N[d][3], N[t][3], N[t][4], lv)
    phases = [p for p in phases if any(i["phase"] == p for i in items)]
    if general in discs:  # General (pre-requisites, SOO, IST) after the disciplines
        discs.remove(general)
        discs.append(general)
    if general in [i["phase"] for i in items] and general not in phases:
        phases.append(general)
    # rows grouped by phase, then discipline, then first appearance
    order = sorted(range(len(items)), key=lambda k: (phases.index(items[k]["phase"]), discs.index(items[k]["disc"]), k))
    remap = {old: new for new, old in enumerate(order)}
    items = [items[k] for k in order]
    for a in acts:
        a["item"] = remap[a["item"]]
    if any(a["stage"] == len(levels) for a in acts):
        levels.append({"key": "Other", "label": "Other", "name": "Not a known level", "tag": "other"})
    _proc_cells(items, acts)
    for it in items:  # equipment count: the most units any level tests
        it["units"] = max((c["n"] for c in it["cells"].values()), default=0)
    return {"title": cfg.get("title") or N[root][3], "branch": N[root][3], "phases": phases, "disciplines": discs,
            "levels": levels, "items": items, "activities": acts, "milestonesSkipped": skipped, "today": today.isoformat()}


COMMISSIONING_COLUMNS = ["phase", "discipline", "type", "level", "wbs", "taskId", "name", "status", "pct", "baselineStart", "baselineFinish",
                         "plannedStart", "plannedFinish", "actualStart", "actualFinish", "finish", "overdue", "delay", "location", "trade", "owner"]


def commissioning_csv_rows(p: dict) -> list[dict]:
    return [{**a, "phase": p["items"][a["item"]]["phase"], "discipline": p["items"][a["item"]]["disc"],
             "type": p["items"][a["item"]]["name"], "level": p["levels"][a["stage"]]["label"]} for a in p["activities"]]


# ============================================================================= MEP procurement page
# Material-wise tracking of a WBS branch whose activity NAMES carry the stage, scope, discipline and
# material (project.json display.mepProcurement), e.g.
#
#   PROC- ORDER FIN - GIS - ELE - Busduct     stage ORDER FIN, scope GIS, discipline ELE, Busduct
#   D&D - TDS - APR - HVAC - GI Ducts         stage TDS-APR (stage-step)
#   PROC- DELV - PH2 - HVAC - Buffer Tanks    stage DELV-PH2 (stage-phase)
#
# Activities with the same scope + discipline + material name (case and punctuation ignored; a cut-off
# name joins the one it is the start of) form one material, whatever WBS node they sit under. One whose
# stages are all design documents (stages with a doc label: TDS items, shop drawings) is a document
# instead, listed under its discipline's doc row (one per label), which sums its documents. Finish,
# overdue and delay are as on the Procurement page.

def mep_procurement(tree: dict, data: dict, today: date) -> dict | None:
    cfg = data.get("mepProcurement") or {}
    path = [re.compile(p, re.I) for p in cfg.get("path") or []]
    rx = re.compile(cfg["pattern"], re.I) if cfg.get("pattern") else None
    if not path or not rx:
        return None
    N = tree["nodes"]
    kids: dict[int, list] = {}
    for i, n in enumerate(N):
        kids.setdefault(n[0], []).append(i)
    root = next((i for i, n in enumerate(N) if n[2] and path[0].search(n[3])), None)
    for step in path[1:]:
        root = None if root is None else next((c for c in kids.get(root, []) if N[c][2] and step.search(N[c][3])), None)
    if root is None:
        return None
    leaves, stack = [], [root]
    while stack:
        for c in kids.get(stack.pop(), []):
            (stack if N[c][2] else leaves).append(c)

    stages = cfg.get("stages") or []
    skey = {s["key"].upper(): k for k, s in enumerate(stages)}
    other = len(stages)
    scopes = {k.upper(): v for k, v in (cfg.get("scopes") or {}).items()}
    discs = {k.upper(): v for k, v in (cfg.get("disciplines") or {}).items()}
    o_sc = {v: k for k, v in reversed(list(enumerate((cfg.get("scopes") or {}).values())))}
    o_d = {v: k for k, v in reversed(list(enumerate((cfg.get("disciplines") or {}).values())))}
    groups = data.get("statusGroups") or {}

    def norm(s):
        return re.sub(r"[^a-z0-9]", "", s.lower())

    keyed: dict[tuple, list] = {}  # (scope, discipline, normalised name) -> [(leaf, name, stage)]
    for i in leaves:
        name = N[i][3].strip()
        m = rx.match(name)
        g = {k: re.sub(r"\s+", " ", v or "").strip() for k, v in m.groupdict().items()} if m else {}
        key = "-".join(x for x in (g.get("stage", "").upper(), g.get("step", "").upper(), g.get("phase", "").upper().replace(" ", "")) if x)
        nm = g.get("name") or name
        sc = scopes.get(g.get("scope", "").upper(), g.get("scope", ""))
        d = discs.get(g.get("disc", "").upper(), g.get("disc", ""))
        keyed.setdefault((sc, d, norm(nm)), []).append((i, nm, skey.get(key, other) if m else other))
    for k in sorted(keyed, key=lambda k: len(k[2])):  # P6 cuts long names: a cut name joins its full one
        longer = sorted((o for o in keyed if o != k and o[:2] == k[:2] and len(k[2]) >= 12 and o[2].startswith(k[2])), key=lambda o: len(o[2]))
        if longer and all(longer[-1][2].startswith(o[2]) for o in longer):  # cut at several lengths: all join the full name
            keyed[longer[-1]] += keyed.pop(k)
    merged = _mep_fuzzy(keyed, stages, other, float(cfg.get("fuzzyMatch") or 0))

    def doc_label(ps):
        labels = {stages[p[2]].get("doc") if p[2] < other else None for p in ps}
        return labels.pop() if len(labels) == 1 and None not in labels else None

    def first_finish(ps):
        return min((N[p[0]][12] for p in ps if N[p[0]][12] is not None), default=10 ** 9)  # planned finish

    items, acts = [], []

    def add(item, ps):
        for p in sorted(ps, key=lambda p: (p[2], _natural(N[p[0]][4]))):
            acts.append(_proc_activity(tree, p[0], item, p[2], groups, today))

    rows = sorted(keyed.items(), key=lambda kp: (o_sc.get(kp[0][0], 99), kp[0][0], o_d.get(kp[0][1], 99), kp[0][1],
                                                  doc_label(kp[1]) is not None, first_finish(kp[1]), kp[0][2]))
    heads: dict[tuple, int] = {}
    for (sc, d, _), ps in rows:
        # the name: the longest one used by the procurement stages (order, delivery), else the longest
        own = [p[1] for p in ps if p[2] == other or not stages[p[2]].get("doc")] or [p[1] for p in ps]
        name = max(own, key=len)
        # names joined by the approximate match (a cut-off name is not an alias)
        aliases = sorted({p[1] for p in ps if not norm(name).startswith(norm(p[1]))}, key=str.lower)
        label = doc_label(ps)
        if label is None:
            add(len(items), ps)
            items.append({"part": sc, "disc": d, "name": name, "kind": "material", **({"aliases": aliases} if aliases else {})})
            continue
        h = heads.get((sc, d, label))
        if h is None:
            h = heads[(sc, d, label)] = len(items)
            items.append({"part": sc, "disc": d, "name": label, "kind": "docs", "children": []})
        items[h]["children"].append(len(items))
        add(len(items), ps)
        items.append({"part": sc, "disc": d, "name": name, "kind": "doc", "parent": h})
    # doc rows come out in finish order of their first document; keep each discipline's rows as sorted above
    rollup = [{**a, "item": items[a["item"]]["parent"]} for a in acts if items[a["item"]]["kind"] == "doc"]
    _proc_cells(items, acts + rollup)
    phases = list(cfg.get("phases") or [])
    return {"title": cfg.get("title") or N[root][3], "branch": N[root][3],
            "parts": list(dict.fromkeys(it["part"] for it in items)),
            "disciplines": list(dict.fromkeys(it["disc"] for it in items)),
            "phases": phases + ["Other"], "stages": [s["label"] for s in stages] + ["Other"],
            "stagePhase": [int(s.get("phase", 0)) for s in stages] + [len(phases)],
            "items": items, "activities": acts, "today": today.isoformat(), "merged": merged}


_FUZZY_STOP = {"and", "with", "for", "of", "the", "including", "incl", "type", "works", "work"}
_FUZZY_NUM = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6"}


def _fuzzy_tokens(s: str) -> list[str]:
    t = [_FUZZY_NUM.get(w, w) for w in re.split(r"[^a-z0-9]+", s.lower()) if w and w not in _FUZZY_STOP]
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in t]  # Cables = Cable


def name_similarity(a: str, b: str) -> float:
    """0..1: how alike two material names are. Character similarity of the cleaned names (case,
    punctuation, plurals, and/with/for, number words ignored), or 0.92 when every word of the shorter
    name (two or more words) is in the longer one and it has just one word more (HT Cables, HT Power Cables)."""
    ta, tb = _fuzzy_tokens(a), _fuzzy_tokens(b)
    r = SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()
    sa, sb = set(ta), set(tb)
    small, big = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    if len(small) >= 2 and small <= big and len(big - small) <= 1:
        r = max(r, 0.92)
    return r


def _mep_fuzzy(keyed: dict, stages: list, other: int, threshold: float) -> list[list[str]]:
    """Join materials of one scope + discipline whose names match at least `threshold` (display.
    mepProcurement.fuzzyMatch, e.g. 0.9), when the two never share a stage (one material has each stage
    once; two drawing sheets of one series share theirs and stay apart). Best matches first, and a
    design-only item (TDS) joins a material before two materials join each other. Returns [[kept, joined]]."""
    if not threshold:
        return []

    def design_only(ps):
        return all(p[2] < other and stages[p[2]].get("doc") for p in ps)

    def label(ps):
        own = [p[1] for p in ps if p[2] == other or not stages[p[2]].get("doc")] or [p[1] for p in ps]
        return max(own, key=len)

    keys = list(keyed)
    pairs = []
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if a[:2] != b[:2]:
                continue
            r = name_similarity(label(keyed[a]), label(keyed[b]))
            if r >= threshold:
                pairs.append((-r, not (design_only(keyed[a]) ^ design_only(keyed[b])), a, b))
    merged, home = [], {k: k for k in keys}

    def find(k):
        while home[k] != k:
            k = home[k]
        return k

    for _, _, a, b in sorted(pairs, key=lambda x: (x[0], x[1], x[2][2], x[3][2])):
        a, b = find(a), find(b)
        if a == b or {p[2] for p in keyed[a]} & {p[2] for p in keyed[b]}:
            continue
        if design_only(keyed[a]) and not design_only(keyed[b]):  # keep the material's key
            a, b = b, a
        merged.append([label(keyed[a]), label(keyed[b])])
        keyed[a] += keyed.pop(b)
        home[b] = a
    return merged


MEP_PROCUREMENT_COLUMNS = ["part", "disc", "item", "kind", "stage", "wbs", "taskId", "name", "status", "pct", "baselineStart",
                           "baselineFinish", "plannedStart", "plannedFinish", "actualStart", "actualFinish", "finish", "overdue", "delay",
                           "location", "trade", "owner"]


def mep_procurement_csv_rows(p: dict) -> list[dict]:
    I = p["items"]
    return [{**a, "part": I[a["item"]]["part"], "disc": I[a["item"]]["disc"], "item": I[a["item"]]["name"],
             "kind": I[a["item"]]["kind"], "stage": p["stages"][a["stage"]]} for a in p["activities"]]


def portfolio_scurve(m: dict, today: date) -> dict | None:
    """The landing card's slice of an S-curve payload: the project's month-by-month
    cumulative curves (baseline, planned, actual up to today) with each month's baseline and actual
    increments, and the baseline vs working plan dates."""
    facts = [f for f in ((m or {}).get("facts") or {}).get("tasks") or [] if f["bs"]]
    total = sum(f["w"] for f in facts)
    if not total:
        return None
    dates = [d for f in facts for d in (f["bs"], f["be"], f["ps"], f["pe"], f["as"], f["ax"]) if d] + [today.isoformat()]
    lo, hi = date.fromisoformat(min(dates)), date.fromisoformat(max(dates))
    months = [date(lo.year, lo.month, 1)]
    while months[-1] <= hi:
        y, mo = divmod(months[-1].month, 12)
        months.append(date(months[-1].year + y, mo + 1, 1))
    idx = {(d.year, d.month): i for i, d in enumerate(months)}
    inc = {k: [0.0] * len(months) for k in ("b", "p", "a")}
    for f in facts:  # spread each task's rate over the months its window covers
        for k, s, e, r in (("b", "bs", "be", "br"), ("p", "ps", "pe", "pr"), ("a", "as", "ax", "ar")):
            if not f[s] or not f[e] or not f[r]:
                continue
            d0, d1 = date.fromisoformat(f[s]), date.fromisoformat(f[e])
            if k == "a":
                d1 = min(d1, today)
            while d0 <= d1:
                i = idx[(d0.year, d0.month)]
                end = min(d1, months[i + 1] - timedelta(days=1))
                inc[k][i] += f[r] * ((end - d0).days + 1)
                d0 = months[i + 1]
    def cum(xs):
        out, c = [0.0], 0.0
        for x in xs[:-1]:
            c += x
            out.append(round(min(100.0, 100 * c / total), 2))
        return out
    a_upto = next(i for i, d in enumerate(months) if d > today)  # month boundaries up to today
    curve = {"months": [d.isoformat()[:7] for d in months], "b": cum(inc["b"]), "p": cum(inc["p"]), "a": cum(inc["a"])[:a_upto],
             "bm": [round(100 * x / total, 3) for x in inc["b"][:-1]], "am": [round(100 * x / total, 3) for x in inc["a"][:-1]]}
    be = max((f["be"] for f in facts if f["be"]), default=None)
    pe = max((f["pe"] for f in facts if f["pe"]), default=None)
    return {"curve": curve, "baselineStart": min(f["bs"] for f in facts), "baselineFinish": be, "plannedFinish": pe,
            "finishVariance": (date.fromisoformat(pe) - date.fromisoformat(be)).days if be and pe else None}


def _baseline_to(f: dict, day: date, s: str = "bs", e: str = "be", r: str = "br") -> float:
    """A task's baseline (or, with ps/pe/pr, planned) weightage due by the end of day."""
    if not f[s] or f[s] > day.isoformat():
        return 0.0
    return f[r] * ((min(date.fromisoformat(f[e]), day) - date.fromisoformat(f[s])).days + 1)


def compute_scurve(tables: dict, data: dict, today: date) -> dict:
    """Page payload. facts.tasks: every weighted task with its baseline rate (br, per day over
    [bs, be]) and earned rate (ar, per day over [as, ax]); summing them reproduces the two daily
    tables for any filter, so the page never re-derives."""
    facts, other = [], []
    for t in tables["master"]:
        if t["weightage"] <= 0:
            # every other child activity, for the Overview's activity counts (no weight, so no S-curve share)
            done = t["percentComplete"] >= 100
            other.append({"id": t.get("taskId"), "n": t.get("taskName"), "a": t["area"], "sl": t["subLocation"], "grp": t["sCurveGroup"],
                          "ph": t["constructionPhase"], "s": t.get("status"), "cr": t.get("critical"), "pc": t["percentComplete"],
                          "bs": t.get("baselineStartDate"), "be": t.get("baselineEndDate"), "ps": t.get("plannedStartDate"),
                          "pe": t.get("plannedEndDate"), "as": t.get("actualStartDate"), "ax": t.get("actualEndDate") if done else None})
            continue
        bs, be = t.get("baselineStartDate"), t.get("baselineEndDate")
        if bs and be and be < bs:
            be = bs
        bdays = (date.fromisoformat(be) - date.fromisoformat(bs)).days + 1 if bs and be else 0
        ps, pe = t.get("plannedStartDate"), t.get("plannedEndDate")
        if ps and pe and pe < ps:
            pe = ps
        pdays = (date.fromisoformat(pe) - date.fromisoformat(ps)).days + 1 if ps and pe else 0
        w = scurve_actual_window(t, today) if t["earnedWeightage"] > 0 else None
        adays = (w[1] - w[0]).days + 1 if w else 0
        facts.append({
            "id": t.get("taskId"), "n": t.get("taskName"), "a": t["area"], "sl": t["subLocation"],
            "grp": t["sCurveGroup"], "ph": t["constructionPhase"], "s": t.get("status"), "cr": t.get("critical"),
            "w": round(t["weightage"], 6), "e": round(t["earnedWeightage"], 6), "pc": t["percentComplete"],
            "bs": bs if bdays else None, "be": be if bdays else None, "br": round(t["weightage"] / bdays, 6) if bdays else 0,
            "ps": ps if pdays else None, "pe": pe if pdays else None, "pr": round(t["weightage"] / pdays, 6) if pdays else 0,
            "as": t.get("actualStartDate") if w else None, "ax": w[1].isoformat() if w else None,
            "ar": round(t["earnedWeightage"] / adays, 6) if adays else 0,
        })
    weighted = [f for f in facts if f["bs"]]
    total = sum(f["w"] for f in weighted)
    earned = sum(f["e"] for f in weighted)
    dates = [d for f in facts for d in (f["bs"], f["be"], f["as"], f["ax"]) if d]
    join = tables["join"]
    return {
        "kind": "scurve", "today": today.isoformat(),
        "totals": {
            "tasks": len(tables["master"]), "weighted": len(facts),
            "complete": sum(1 for f in facts if f["pc"] >= 100),
            "weightage": total, "earned": earned,
            "actualPct": round(100 * earned / total, 2) if total else None,
            "baselinePct": round(100 * sum(_baseline_to(f, today) for f in weighted) / total, 2) if total else None,
            "plannedPct": round(100 * sum(_baseline_to(f, today, "ps", "pe", "pr") for f in weighted) / total, 2) if total else None,
            "baselineDays": len(tables["baseline"]), "plannedDays": len(tables["planned"]), "actualDays": len(tables["actual"]),
            "joinBoth": sum(1 for r in join if r["match"] == "both"),
            "joinMasterOnly": sum(1 for r in join if r["match"] == "master only"),
            "joinLinkedOnly": sum(1 for r in join if r["match"] == "linked only"),
        },
        "range": {"from": min(dates) if dates else None, "to": max(dates) if dates else None},
        "join": {"linked": tables["linked"], "rows": join},
        "facts": {"tasks": facts, "other": other},
    }


def scurve_status(metrics: dict) -> str | None:
    t = (metrics or {}).get("totals") or {}
    if not t.get("weighted"):
        return None
    return "Completed" if t["complete"] == t["weighted"] else "Started" if t["earned"] else "Not started"


def scurve_invariants(tables: dict, metrics: dict) -> list[str]:
    problems = []
    master = tables["master"]
    if len({t["guid"] for t in master}) != len(master):
        problems.append("master table has duplicate guids")
    b = sum(r["baselineWeightage"] for r in tables["baseline"])
    expect = sum(t["weightage"] for t in master if t["weightage"] > 0 and t.get("baselineStartDate") and t.get("baselineEndDate"))
    if abs(b - expect) > 1e-6 * max(1.0, expect):
        problems.append("baseline daily table sums to %.4f, master weightage with a baseline is %.4f" % (b, expect))
    pl = sum(r["plannedWeightage"] for r in tables["planned"])
    expect = sum(t["weightage"] for t in master if t["weightage"] > 0 and t.get("plannedStartDate") and t.get("plannedEndDate"))
    if abs(pl - expect) > 1e-6 * max(1.0, expect):
        problems.append("planned daily table sums to %.4f, master weightage with planned dates is %.4f" % (pl, expect))
    a = sum(r["earnedWeightage"] for r in tables["actual"])
    by_rate = sum(f["ar"] * ((date.fromisoformat(f["ax"]) - date.fromisoformat(f["as"])).days + 1) for f in metrics["facts"]["tasks"] if f["ax"])
    if abs(a - by_rate) > 1e-4 * max(1.0, a):  # page rates are rounded to 6 decimals
        problems.append("actual daily table (%.4f) does not match the page's earned rates (%.4f)" % (a, by_rate))
    return problems


# ----------------------------------------------------------------------------- workforce (labour)
#
# The workforce feed (type=workForce) has one row per activity: {activityGuid, workforceData:
# [{date (epoch ms, IST midnight), plannedWorkers, actualWorkers}]}. Each guid is matched to the
# JUI task feed (every row, any task type: the daily labour report tasks are not Construction
# tasks), latest history row per guid. A matched task's trade is its `trade` (else its name); its
# category, shift and DLR month come from its parents, e.g. Workers < Day Shift < DLR-Mar-2026.
#
#   daily   one row per activity and date: trade, category, shift, planned and actual workers
#   trade   per trade and calendar month: man-days planned and actual, reporting days, average
#
# A reporting day is a date with at least one record in the feed. Average daily workforce over a
# date range = actual man-days in the range / reporting days in the range, so trade averages add
# up to the total. The page re-cuts the same daily facts by date range, shift, category and trade.

WF_COLUMNS = ["date", "guid", "taskId", "trade", "category", "shift", "dlr", "plannedWorkers", "actualWorkers", "matched"]
WF_TRADE_COLUMNS = ["trade", "month", "reportingDays", "plannedManDays", "actualManDays", "avgDailyWorkforce"]
WF_FILES = {"daily": "workforce_daily.csv", "trade": "workforce_trade_month.csv"}
WF_UNMATCHED = "Not in the task feed"
SHIFT_RE = re.compile(r"\bshift\b", re.I)
DLR_RE = re.compile(r"^DLR-", re.I)


def _wf_date(ms) -> date | None:
    try:
        return (datetime(1970, 1, 1) + timedelta(milliseconds=float(ms), hours=5, minutes=30)).date()
    except (TypeError, ValueError, OverflowError):
        return None


def guids_under(task_rows: list[dict], wbs_name: str) -> set[str]:
    """Upper-case guids of every task below the WBS node(s) named wbs_name (by parentGUID, latest row
    per guid; the name compared without case or extra spaces)."""
    norm = lambda v: re.sub(r"\s+", " ", str(v or "")).strip().lower()
    latest = {g.upper(): r for g, r in latest_rows(task_rows).items()}
    roots = {g for g, r in latest.items() if norm(r.get("taskName")) == norm(wbs_name)}
    out: set[str] = set()
    for g, r in latest.items():
        p, hops = str(r.get("parentGUID") or "").upper(), 0
        while p and hops < 20:
            if p in roots:
                out.add(g)
                break
            p = str((latest.get(p) or {}).get("parentGUID") or "").upper()
            hops += 1
    return out


def workforce_tables(wf_rows: list[dict], task_rows: list[dict], data: dict) -> dict:
    cfg = data.get("workforce") or {}
    general = cfg.get("noShift", "No shift split")
    latest: dict[str, dict] = {}
    for r in task_rows:
        g = str(r.get("guid") or "").upper()
        if not g:
            continue
        seen = latest.get(g)
        if seen is None or (parse_dt(r.get("historyDateTime")) or datetime.min) > (parse_dt(seen.get("historyDateTime")) or datetime.min):
            latest[g] = r

    def ancestors(r):
        out, p = [], str(r.get("parentGUID") or "").upper()
        while p and p in latest and len(out) < 8:
            out.append(re.sub(r"\s+", " ", str(latest[p].get("taskName") or "")).strip())
            p = str(latest[p].get("parentGUID") or "").upper()
        return out

    daily, acts = [], []
    for w in wf_rows:
        g = str(w.get("activityGuid") or "").upper()
        if not g:
            continue
        r = latest.get(g)
        if r:
            up = ancestors(r)
            trade = re.sub(r"\s+", " ", str(r.get("trade") or r.get("taskName") or "")).strip() or "Unnamed"
            shift = next((a for a in up if SHIFT_RE.search(a)), general)
            dlr = next((a for a in up if DLR_RE.match(a)), "")
            category = up[0] if up and not SHIFT_RE.search(up[0]) and not DLR_RE.match(up[0]) else "Other"
            info = {"guid": g, "taskId": r.get("taskId"), "trade": trade, "category": category, "shift": shift, "dlr": dlr, "matched": True}
        else:
            info = {"guid": g, "taskId": None, "trade": WF_UNMATCHED, "category": WF_UNMATCHED, "shift": general, "dlr": "", "matched": False}
        acts.append(info)
        for p in w.get("workforceData") or []:
            d = _wf_date(p.get("date"))
            if d is None:
                continue
            daily.append({**info, "date": d.isoformat(), "plannedWorkers": num(p.get("plannedWorkers")), "actualWorkers": num(p.get("actualWorkers"))})
    daily.sort(key=lambda x: (x["date"], x["trade"], x["category"], x["shift"]))

    days_by_month: dict[str, set] = {}
    for x in daily:
        days_by_month.setdefault(x["date"][:7], set()).add(x["date"])
    agg: dict[tuple, list] = {}
    for x in daily:
        a = agg.setdefault((x["trade"], x["date"][:7]), [0.0, 0.0])
        a[0] += x["plannedWorkers"]
        a[1] += x["actualWorkers"]
    trade = []
    for (t, m), (p, a) in sorted(agg.items()):
        n = len(days_by_month[m])
        trade.append({"trade": t, "month": m, "reportingDays": n, "plannedManDays": p, "actualManDays": a,
                      "avgDailyWorkforce": round(a / n, 4) if n else None})
    return {"daily": daily, "trade": trade, "activities": acts}


def write_workforce_tables(tables: dict, out_dir: str, published_dir: str | None = None) -> None:
    for d in (out_dir, published_dir):
        if d:
            _write_csv(os.path.join(d, WF_FILES["daily"]), tables["daily"], WF_COLUMNS)
            _write_csv(os.path.join(d, WF_FILES["trade"]), tables["trade"], WF_TRADE_COLUMNS)


def compute_workforce(tables: dict, data: dict, today: date) -> dict:
    """Page facts: combos [trade, category, shift] and points [combo, day, planned, actual];
    the page sums them per date range and filter."""
    combos, ci, pts = [], {}, {}
    days = sorted({x["date"] for x in tables["daily"]})
    di = {d: i for i, d in enumerate(days)}
    for x in tables["daily"]:
        k = (x["trade"], x["category"], x["shift"])
        if k not in ci:
            ci[k] = len(combos)
            combos.append(list(k))
        pp = pts.setdefault((ci[k], di[x["date"]]), [0.0, 0.0])
        pp[0] += x["plannedWorkers"]
        pp[1] += x["actualWorkers"]
    acts = tables["activities"]
    matched = [a for a in acts if a["matched"]]
    p_all = sum(x["plannedWorkers"] for x in tables["daily"])
    a_all = sum(x["actualWorkers"] for x in tables["daily"])
    return {
        "facts": {"combos": combos, "days": days,
                  "pts": [[k[0], k[1], round(v[0], 4), round(v[1], 4)] for k, v in sorted(pts.items(), key=lambda kv: (kv[0][1], kv[0][0]))]},
        "totals": {"activities": len(acts), "matched": len(matched), "unmatched": len(acts) - len(matched),
                   "unmatchedPoints": sum(1 for x in tables["daily"] if not x["matched"]),
                   "unmatchedActual": sum(x["actualWorkers"] for x in tables["daily"] if not x["matched"]),
                   "points": len(tables["daily"]), "days": len(days),
                   "first": days[0] if days else None, "last": days[-1] if days else None,
                   "plannedManDays": p_all, "actualManDays": a_all,
                   "trades": len({a["trade"] for a in matched}),
                   "avgDaily": round(a_all / len(days), 4) if days else None},
        "today": today.isoformat(),
    }


def workforce_invariants(tables: dict, metrics: dict) -> list[str]:
    problems = []
    seen = set()
    for x in tables["daily"]:
        k = (x["guid"], x["date"])
        if k in seen:
            problems.append("workforce has two records for %s on %s" % k)
            break
        seen.add(k)
    total = metrics["totals"]["actualManDays"]
    a = sum(p[3] for p in metrics["facts"]["pts"])
    if abs(a - total) > 1e-3 * max(1.0, a):
        problems.append("workforce page facts sum to %.2f actual man-days, the daily table to %.2f" % (a, total))
    t = sum(r["actualManDays"] for r in tables["trade"])
    if abs(t - total) > 1e-3 * max(1.0, t):
        problems.append("trade x month table sums to %.2f actual man-days, the daily table to %.2f" % (t, total))
    return problems


# ----------------------------------------------------------------------------- BIM links (3D model)
#
# The site model's element table (<model>.meta.json, written by build/ifc_model.py from the IFC's
# "VisiLean" property set: Workset, Comments, Mark) is linked to Table 2 by the element mark in
# the task name: DC3B-C39-FT-CW (footing of column C39 in the DC building), DC2-SF-C52 (column
# C52 on the second floor), GIS-GB44-PB-RCC (plinth beam GB44 of the GIS building).
#
#   building  task: name prefix or location (DC / DG / GIS); element: Comments, else storey, else
#             Workset, by the patterns in data.bim.buildings (first match wins)
#   mark      the first mark-like token of the task name (data.bim.markPattern)
#   level     a level code at the end of the task's location (DC Building_DC-1_FL / _GF / _1F /
#             _2F: data.bim.locationLevel) keeps the elements whose mid-height is in that band
#             (data.bim.levelBands, metres: the stub column at FL, the ground-floor column at GF,
#             ...); else a floor code in the task name (1F, SF, ...) keeps the elements on that
#             storey (data.bim.levels); footing / plinth tasks keep the foundation-level ones
#             (data.bim.foundation); when that leaves none, every candidate stays
#   fallback  a mark found in one building only links whatever the element's Comments say
#
# Element ID (data.bim.elementIds; the task custom field "Element ID", e.g. DC-1_StubColumn_FL_All):
#   <zone>_<type>_<level>[_All | _<mark>]. The zone is a plan rectangle (DC-1 ... from the pour plan,
#   DG-1 / DG-2 from the DG columns), the type a set of IFC classes (StubColumn, Column, plinthbeam,
#   Footing, Wall, Beam), the level a height band: for columns, walls, plinth beams and footings
#   the floor they stand on (mid-height: FL foundation / ground level, GF, 1F, 2F ...), for slabs
#   and beams the slab they make (top: FL the grade slab, GF the ground-floor roof slab, 1F the
#   first-floor roof slab ...). "_All" takes every such element; anything else is a Mark. All the
#   tasks with one ID give its status to its elements; Slab IDs colour the pour zones instead,
#   point by point. Tasks without an Element ID fall back to the mark rules below.
#
# Two more link kinds, from data.bim (project.json display.bim), for elements without a usable mark:
#   groups  elements chosen by class / Comments / storey, linked as one set to the tasks chosen by
#           subtrade / location (e.g. the DC plinth beams and the DC plinth-beam tasks)
#   pours   areas of a floor in model coordinates (from the grid lines of a pour plan); every slab
#           element of that level inside the building takes, point by point, the state of the pour
#           task (by location and level) whose area it lies in; the page colours it per pour
#
# An element's state is a VisiLean status taken from all its tasks (element_status): their common
# status when they agree; Complete when all are Complete / Quality checked; else Stopped,
# Rejected at quality check, Warning or Started when any task has it; Started when some are done
# and the rest wait (work under way); else the least ready of Not Committed, Not Ready, Ready,
# Forced Ready. The page colours it with data.statusColors.

BIM_DEFAULTS = {
    "buildings": [["GIS", r"GIS"], ["DG", r"\bDG\b|DG BLDG|DG FOUNDATION|DG-\d"], ["DC", r"\bDC"]],
    "markPattern": r"(?<![A-Z])(PB|GB|SW|LW|FC|C|B|F)(\d+[A-Z]?)(?![0-9])",
    "taskPrefix": r"^(DC\d[AB]?|DG-?\d|DG|GIS|SS)\s*-\s*",
    "levels": {"GF": "GROUND|FGL", "1F": "FIRST", "SF": "SECOND", "2F": "SECOND", "3F": "THIRD", "4F": "FOURTH", "TF": "TERRACE"},
    "levelPattern": r"-(\d+F|GF|SF|TF)-",
    "foundationTask": r"(^|-)(FT|PCC|PB|GB)(-|$)",
    "foundation": r"FOUNDATION|FGL|RAFT|BOF|GIS L0|PLINTH",
    "locationLevel": r"_(FL|GF|\d+F|TF)$",
    "levelBands": {},
}


DONE_STATUSES = ("Complete", "Quality checked")


def element_status(statuses: list[str]) -> str | None:
    st = [s for s in statuses if s]
    if not st:
        return None
    u = set(st)
    if len(u) == 1:
        return st[0]
    if u <= set(DONE_STATUSES):
        return "Complete"
    for k in ("Stopped", "Rejected at quality check", "Warning", "Started"):
        if k in u:
            return k
    if u & set(DONE_STATUSES):
        return "Started"  # some done, the rest waiting: the element is under way
    for k in ("Not Committed", "Not Ready", "Ready", "Forced Ready"):
        if k in u:
            return k
    return sorted(u)[0]


def bim_links(meta: dict, tasks: list[dict], data: dict, today: date, boxes: list | None = None) -> dict:
    """boxes: per element [minx, miny, minz, maxx, maxy, maxz] in model metres (from the model
    binary), needed for pours and for groups with a z range."""
    cfg = {**BIM_DEFAULTS, **(data.get("bim") or {})}
    S, F = meta["strings"], meta["fields"]
    col = {k: F.index(k) for k in F}
    get = lambda row, k: S[row[col[k]]] if k in col else ""
    brx = [(b, re.compile(p, re.I)) for b, p in cfg["buildings"]]

    def building(*texts):
        for t in texts:
            for b, rx in brx:
                if t and rx.search(t):
                    return b
        return ""

    by_mark: dict[tuple, list[int]] = {}
    mark_bldgs: dict[str, set] = {}
    for i, row in enumerate(meta["rows"]):
        mk = re.sub(r"\s+", "", get(row, "Mark")).upper()
        if not mk:
            continue
        b = building(get(row, "Comments"), get(row, "storey"), get(row, "Workset"))
        by_mark.setdefault((b, mk), []).append(i)
        mark_bldgs.setdefault(mk, set()).add(b)

    mrx, prx, lrx = re.compile(cfg["markPattern"]), re.compile(cfg["taskPrefix"], re.I), re.compile(cfg["levelPattern"], re.I)
    frx, fdn = re.compile(cfg["foundationTask"], re.I), re.compile(cfg["foundation"], re.I)
    levels = {k.upper(): re.compile(v, re.I) for k, v in cfg["levels"].items()}
    llrx = re.compile(cfg["locationLevel"], re.I)
    bands = {k.upper(): v for k, v in (cfg.get("levelBands") or {}).items()}
    out_tasks, el_tasks = [], {}
    stats = Counter()

    def compact(t):
        g = status_group(t.get("status"), data)
        overdue = g != "complete" and bool(t.get("plannedEndDate")) and t["plannedEndDate"] < today.isoformat()
        out_tasks.append({"n": (t.get("taskName") or "").strip(), "id": t.get("taskId"), "st": t.get("status"), "g": g, "od": overdue,
                          "pc": round(num(t.get("percentComplete")), 1), "sub": t.get("subtrade"), "loc": t.get("location"),
                          "ps": t.get("plannedStartDate"), "pe": t.get("plannedEndDate"), "as": t.get("actualStartDate"), "ae": t.get("actualEndDate")})
        return len(out_tasks) - 1
    for t in tasks:
        if t.get("elementId") and (cfg.get("elementIds") or {}).get("exclusive", True):
            continue  # linked by its Element ID
        name = (t.get("taskName") or "").strip()
        n = re.sub(r"\s*-\s*", "-", name.upper())
        m = mrx.search(prx.sub("", n))
        if not m:
            continue
        mark = m.group(1) + m.group(2)
        b = building(n.split("-", 1)[0], t.get("location") or "")
        stats["tasks with a mark"] += 1
        cands = by_mark.get((b, mark))
        if not cands and len(mark_bldgs.get(mark, ())) == 1:  # the mark is in one building only
            cands = by_mark[(next(iter(mark_bldgs[mark])), mark)]
            stats["linked by mark alone"] += 1
        if not cands:
            stats["not linked"] += 1
            kind = "plinth beam" if mark[:2] in ("PB", "GB") else "column / footing" if mark[0] == "C" else "other"
            stats["not linked: " + kind] += 1
            continue
        lv = lrx.search(n)
        ll = llrx.search(str(t.get("location") or "").strip())
        band = bands.get(ll.group(1).upper()) if ll else None
        if band and boxes:  # the level in the location: the element piece at that height
            keep = [i for i in cands if band[0] <= (boxes[i][2] + boxes[i][5]) / 2 < band[1]]
            stats["placed by location level"] += 1
        elif lv and lv.group(1).upper() in levels:
            keep = [i for i in cands if levels[lv.group(1).upper()].search(get(meta["rows"][i], "storey"))]
        elif frx.search(n):
            keep = [i for i in cands if fdn.search(get(meta["rows"][i], "storey"))]
        else:
            keep = []
        cands = keep or cands
        ti = compact(t)
        for i in cands:
            el_tasks.setdefault(i, []).append(ti)
        stats["linked"] += 1
    def rx(p):
        return re.compile(p, re.I) if p else None

    def el_match(i, f):
        row = meta["rows"][i]
        if f.get("class") and get(row, "class") not in f["class"]:
            return False
        for k, fld in (("comments", "Comments"), ("storey", "storey"), ("name", "name"), ("workset", "Workset")):
            if f.get(k) and not re.search(f[k], get(row, fld), re.I):
                return False
        if f.get("z") and boxes:
            z = boxes[i][5]
            if not (f["z"][0] <= z <= f["z"][1]):
                return False
        if f.get("inside") and boxes:  # the element's plan centre within [x0, x1, y0, y1]
            b, r = boxes[i], f["inside"]
            cx, cy = (b[0] + b[3]) / 2, (b[1] + b[4]) / 2
            if not (r[0] <= cx <= r[1] and r[2] <= cy <= r[3]):
                return False
        return True

    def task_match(t, f):
        for k, fld in (("subtrade", "subtrade"), ("location", "location"), ("name", "taskName")):
            if f.get(k) and not re.search(f[k], str(t.get(fld) or ""), re.I):
                return False
        return True

    groups_out, el_group = [], {}

    def add_group(label, els, tl, kind):
        sts = [str(t.get("status") or "") for t in tl]
        order = sorted(range(len(tl)), key=lambda k: (sts[k] in DONE_STATUSES, str(tl[k].get("plannedEndDate") or "")))
        gi = len(groups_out)
        groups_out.append({"label": label, "kind": kind, "tasks": [compact(tl[k]) for k in order[:8]], "total": len(tl),
                           "state": element_status(sts), "elements": len(els), "count": dict(Counter(sts))})
        for i in els:
            el_group.setdefault(i, []).append(gi)
        return gi

    # element IDs: the task's custom field names a set of elements
    ec = cfg.get("elementIds") or {}
    id_zone_tasks: dict[tuple, list] = {}
    if ec and boxes:
        idrx = re.compile(ec["pattern"], re.I)
        zrect = {k.upper(): v for k, v in (ec.get("zones") or {}).items()}
        zlev = {lv.upper(): {k.upper(): v for k, v in zs.items()} for lv, zs in (ec.get("zonesByLevel") or {}).items()}
        types = {k.lower(): v for k, v in (ec.get("types") or {}).items()}
        mid, top = ec.get("midBands") or {}, ec.get("topBands") or {}
        by_id: dict[str, list] = {}
        for t in tasks:
            v = re.sub(r"\s+", "", str(t.get("elementId") or ""))
            if v:
                by_id.setdefault(v, []).append(t)
        for v, tl in sorted(by_id.items()):
            m = idrx.match(v)
            if not m:
                stats["element ID not understood"] += 1
                continue
            zone, typ, lvl, which = m.group("zone").upper(), m.group("type").lower(), m.group("level").upper(), (m.group("which") or "All")
            ty = types.get(typ)
            zr = zlev.get(lvl, {}).get(zone) or zrect.get(zone)  # a level may have its own zones (foundations)
            if ty is None or zr is None:
                stats["element ID with unknown " + ("type" if ty is None else "zone")] += len(tl)
                continue
            if ty.get("pour"):  # slabs: the pour zone of that level, coloured point by point
                id_zone_tasks.setdefault((zone, lvl), []).extend(tl)
                stats["element ID tasks on pours"] += len(tl)
                continue
            band = (top if ty.get("height") == "top" else mid).get(lvl)
            r = zr
            els = []
            for i in range(len(meta["rows"])):
                b = boxes[i]
                if not (r[0] <= (b[0] + b[3]) / 2 <= r[1] and r[2] <= (b[1] + b[4]) / 2 <= r[3]):
                    continue
                if band and not (band[0] <= ((b[2] + b[5]) / 2 if ty.get("height") != "top" else b[5]) < band[1]):
                    continue
                if not el_match(i, ty):
                    continue
                if which.upper() != "ALL" and re.sub(r"\s+", "", get(meta["rows"][i], "Mark")).upper() != which.upper():
                    continue
                els.append(i)
            if not els:
                stats["element ID without elements"] += len(tl)
                continue
            add_group(v, els, tl, "elementId")
            stats["element ID tasks linked"] += len(tl)
            stats["element ID groups"] += 1

    # groups: a set of elements linked to a set of tasks (summarised in the panel, not listed)
    for gcfg in cfg.get("groups") or []:
        els = [i for i in range(len(meta["rows"])) if el_match(i, gcfg.get("elements") or {})]
        tl = [t for t in tasks if task_match(t, gcfg.get("tasks") or {})]
        if not els or not tl:
            stats["group without elements or tasks: " + gcfg.get("label", "?")] += 1
            continue
        add_group(gcfg.get("label"), els, tl, "group")  # the page gets their counts and a few of them
        stats["group " + gcfg.get("label", "?")] = len(els)

    # pours: floor areas of the pour plan, coloured point by point
    zones, el_zone = [], {}
    pc = cfg.get("pours") or {}
    if pc and boxes:
        levels = pc.get("levels") or {}
        lvl_names = list(levels)
        lrx, locrx, lfl = rx(pc.get("taskLevel")), rx(pc.get("taskLocation")), rx(pc.get("taskLevelFromLocation"))
        by_level = pc.get("zonesByLevel") or {}
        for li, lv in enumerate(lvl_names):
            for name, rect in (by_level.get(lv) or pc.get("zones") or {}).items():
                tl = []
                for t in tasks:
                    if pc.get("taskName") and not re.search(pc["taskName"], str(t.get("taskName") or ""), re.I):
                        continue
                    lm = lrx.search(str(t.get("subtrade") or "")) if lrx else None
                    if not lm and lfl:  # no slab subtrade: the level at the end of the location
                        lm = lfl.search(str(t.get("location") or "").strip())
                    lo = locrx.search(str(t.get("location") or "").strip()) if locrx else None
                    if lm and lo and lm.group(1).upper() == lv.upper() and lo.group(1).upper() == name.upper():
                        tl.append(t)
                if (name.upper(), lv.upper()) in id_zone_tasks:
                    tl = id_zone_tasks[(name.upper(), lv.upper())]
                tis = [compact(t) for t in tl]
                zones.append({"name": name, "level": lv, "li": li, "rect": rect, "tasks": tis,
                              "state": element_status([out_tasks[k]["st"] for k in tis])})
        x0 = min(z["rect"][0] for z in zones) - 1
        x1 = max(z["rect"][1] for z in zones) + 1
        y0 = min(z["rect"][2] for z in zones) - 1
        y1 = max(z["rect"][3] for z in zones) + 1
        ef = pc.get("elements") or {}
        for i in range(len(meta["rows"])):
            if not el_match(i, ef):
                continue
            b = boxes[i]
            cx, cy = (b[0] + b[3]) / 2, (b[1] + b[4]) / 2
            if not (x0 <= cx <= x1 and y0 <= cy <= y1):
                continue
            for li, lv in enumerate(lvl_names):
                if levels[lv][0] <= b[5] <= levels[lv][1]:
                    el_zone[i] = li
                    break
        stats["slab elements in pours"] = len(el_zone)
        missing = {k for k in id_zone_tasks if not any(z["name"].upper() == k[0] and z["level"].upper() == k[1] for z in zones)}
        if missing:
            stats["slab element IDs without a pour zone or level"] = len(missing)
        stats["pour tasks"] = sum(len(z["tasks"]) for z in zones)

    state = {}
    for i in set(el_tasks) | set(el_group):
        state[i] = element_status([out_tasks[k]["st"] for k in el_tasks.get(i, [])] + [groups_out[g]["state"] for g in el_group.get(i, [])])
    stats["elements linked"] = len(el_tasks)
    for k, v in Counter(state.values()).items():
        stats["elements " + k] = v
    return {"tasks": out_tasks, "elements": {str(i): ts for i, ts in sorted(el_tasks.items())},
            "state": {str(i): s for i, s in sorted(state.items())},
            "groups": groups_out, "elGroup": {str(i): g for i, g in sorted(el_group.items())},
            "zones": zones, "elZone": {str(i): z for i, z in sorted(el_zone.items())},
            "levels": list((pc.get("levels") or {}).keys()) if pc else [],
            "levelZ": dict(pc.get("levels") or {}) if pc else {}, "levelNames": dict(pc.get("levelNames") or {}) if pc else {},
            "cuts": cfg.get("cuts") or [], "stats": dict(stats)}


# ============================================================================= Critical path page
# The master schedule's logic: the type=taskRelationship feed (each activity's predecessors with
# type FS / SS / FF / SF and lag in days) over its task feed, scheduled again in calendar days:
#
#   Dates     days since WBS_EPOCH. A planned finish is the day after the last working day (a 1-day
#             task runs ps..ps+1), so duration = finish - start, and FS lag 0 starts on that finish
#   Plan      each activity keeps its planned finish; its start is the later of its planned start and
#             what its predecessors' planned dates allow (up to calendarGap days counts as following
#             the logic). A milestone has no duration and follows its predecessors
#   Forward   complete: actual dates. started: finishes on its planned finish (or later when an FF / SF
#             predecessor holds it). not started: starts on its start above, or later when a
#             predecessor holds it (FS pred finish + lag, SS pred start + lag, FF pred finish + lag -
#             duration, SF pred start + lag - duration). Run twice: "plan" as it stands, and "forecast"
#             where open work cannot start or finish before today. plan - planned dates = where the
#             planned dates break their own logic; forecast - plan = what overdue work adds
#   Backward  latest finish from the target (the planned project finish, or the baseline) back through
#             the open successors; total float = latest finish - forecast finish. Critical: <= 0;
#             negative = how far its chain runs past the target
#   Driver    the predecessor that sets an activity's forecast start (or finish); the driving path is
#             the chain of drivers back from the activity that sets the forecast project finish
#   Delayed   open, and its planned start has passed while not started, or its planned finish has
#             passed (as on the Overview). A root cause: delayed, and not pushed there by a predecessor
#             that overdue work has itself pushed; its impact is every activity it pushes later
#   Loops     a link that closes a loop (found depth first in planned start order) is left out

LOGIC_TYPES = ("FS", "SS", "FF", "SF")
LOGIC_STATES = ("complete", "started", "notStarted")
LOGIC_WHY = ("actual", "plan", "today", "logic")  # what sets an activity's forecast start (finish when started)
LOGIC_ACT = ["taskId", "name", "group", "parent", "status", "state", "pct", "milestone",
             "bs", "be", "ps", "pe", "as", "ae", "es", "ef", "lf", "tf", "driver", "why", "pf", "dur"]


def schedule_logic(rows: list[dict], rel: list[dict], data: dict, today: date) -> tuple[dict, dict] | None:
    """-> (summary for the page, detail for dist/<key>/logic.json), or None without relationships."""
    cfg = data.get("logic") or {}
    near, high, long_ = int(cfg.get("nearCritical", 10)), int(cfg.get("highFloat", 44)), int(cfg.get("longDuration", 44))
    latest = latest_rows(rows)
    groups = data.get("statusGroups") or {}
    T = (today - WBS_EPOCH).days
    ids, seen = [], set()
    for r in rel or []:
        g = r.get("Guid") if isinstance(r, dict) else None
        if g in latest and g not in seen and latest[g].get("parent") is not True:
            seen.add(g)
            ids.append(g)
    if not ids:
        return None
    idx = {g: i for i, g in enumerate(ids)}
    n = len(ids)

    S = {"group": [], "parent": [], "status": []}
    ix = {k: {} for k in S}

    def ref(kind, v):
        v = _clean(v) or "—"
        if v not in ix[kind]:
            ix[kind][v] = len(S[kind])
            S[kind].append(v)
        return ix[kind][v]

    days_of: dict = {}

    def day(v):  # the same few thousand dates repeat over 150,000 fields: parse each once
        if v not in days_of:
            d = parse_date(v)
            days_of[v] = (d - WBS_EPOCH).days if d else None
        return days_of[v]

    def ancestors(g):
        out, x, seen_ = [], latest[g].get("parentGUID"), {g}
        while x and x in latest and x not in seen_:
            seen_.add(x)
            out.append(x)
            x = latest[x].get("parentGUID")
        return out

    A, state = [], []
    for g in ids:
        r = latest[g]
        st = _clean(r.get("status"))
        pc = round(max(0.0, min(100.0, num(r.get("percentComplete")))), 1)
        sg = groups.get(st) or ("complete" if re.search(r"complet|quality checked", st, re.I) else
                                "started" if re.search(r"start", st, re.I) else "notStarted")
        if pc >= 100:
            sg = "complete"
        tt = _clean(r.get("taskType")).lower()
        ms = 0 if "milestone" not in tt else 1 if "start" in tt else 2
        anc = ancestors(g)
        grp = latest[anc[-2]].get("taskName") if len(anc) >= 2 else latest[anc[0]].get("taskName") if anc else ""
        par = latest[anc[0]].get("taskName") if anc else ""
        A.append([_clean(r.get("taskId")), _clean(r.get("taskName")), ref("group", grp), ref("parent", par), ref("status", st),
                  LOGIC_STATES.index(sg), pc, ms, *[day(r.get(k)) for k in WBS_DATES], None, None, None, None, -1, 0])
        state.append(sg)

    preds = [[] for _ in range(n)]
    succs = [[] for _ in range(n)]
    links, unknown, done_rows = [], 0, set()
    for r in rel:
        s = idx.get(r.get("Guid")) if isinstance(r, dict) else None
        if s is None or s in done_rows:
            continue
        done_rows.add(s)
        for p in r.get("Predecessor") or []:
            pi = idx.get(p.get("PredecessorId"))
            if pi is None or pi == s:
                unknown += 1
                continue
            t = str(p.get("Predecessor_type") or "FS").upper()
            k = len(links)
            links.append([pi, s, LOGIC_TYPES.index(t) if t in LOGIC_TYPES else 0, int(round(num(p.get("LagDuration"))))])
            preds[s].append(k)
            succs[pi].append(k)

    # order: depth first in planned start order; a link that closes a loop (it points back in time,
    # e.g. DC-1 -> DC-2 after DC-2 -> DC-3 -> DC-4 -> DC-1) is left out of the analysis and reported
    BIG = 10 ** 7

    def when(i):
        return (A[i][10] if A[i][10] is not None else A[i][11] if A[i][11] is not None else BIG, i)

    out_sorted = [sorted(succs[i], key=lambda k: when(links[k][1])) for i in range(n)]
    mark, post, loop_links = [0] * n, [], set()
    for s0 in sorted(range(n), key=when):
        if mark[s0]:
            continue
        mark[s0] = 1
        stack = [(s0, 0)]
        while stack:
            i, j = stack[-1]
            if j < len(out_sorted[i]):
                stack[-1] = (i, j + 1)
                k = out_sorted[i][j]
                s = links[k][1]
                if mark[s] == 1:
                    loop_links.add(k)
                elif not mark[s]:
                    mark[s] = 1
                    stack.append((s, 0))
            else:
                mark[i] = 2
                post.append(i)
                stack.pop()
    order = post[::-1]
    if loop_links:
        preds = [[k for k in ks if k not in loop_links] for ks in preds]
        succs = [[k for k in ks if k not in loop_links] for ks in succs]

    # Each activity keeps its planned finish. Its start is the later of its planned start and what its
    # predecessors' planned dates allow (VisiLean's planned start can sit before that: Delivery-1 planned
    # from 14 Oct, FS after a fabrication planned to 23 Dec); a planned start up to calendarGap days after
    # the logic (a weekend or holiday between) follows it. Duration = planned finish - that start; a
    # milestone has none and is reached when its predecessors allow (its own date only without them).
    # Two passes over these:
    #   plan      actual dates for work done or started, open work on its plan: it moves only where
    #             the planned dates break their own logic
    #   forecast  the same, and open work no earlier than today: what overdue work adds
    gap = int(cfg.get("calendarGap", 3))
    PS, dur = [None] * n, [0] * n
    for i in order:
        ps, pe = A[i][10], A[i][11]
        lg = None
        for k in preds[i]:
            p, _, t, lag = links[k]
            c = A[p][11] if t == 0 else PS[p] if t == 1 else None
            if c is not None:
                lg = c + lag if lg is None else max(lg, c + lag)
        if A[i][7]:
            PS[i] = lg if lg is not None else ps if ps is not None else pe
            continue
        lo = ps if lg is None else lg if ps is None or ps - lg <= gap else max(ps, lg)
        if pe is not None and lo is not None:
            lo = min(lo, pe)
        PS[i] = lo
        dur[i] = max(0, pe - lo) if pe is not None and lo is not None else 0

    def forward(progress):  # progress False: actual dates still count, but open work is not held to today
        ES, EF, drv, why = [None] * n, [None] * n, [-1] * n, [1] * n
        for i in order:
            a = A[i]
            ps, pe, ast, aen = a[10], a[11], a[12], a[13]
            d = dur[i]
            if state[i] == "complete":
                es = ast if ast is not None else ps if ps is not None else pe if pe is not None else T
                ef = aen if aen is not None else pe if pe is not None else es
                ES[i], EF[i], why[i] = es, max(es, ef), 0
                continue
            if state[i] == "started":
                es = ast if ast is not None else min(ps, T) if ps is not None else T
                ef, w = (pe, 1) if pe is not None and (pe >= T or not progress) else (T, 2)
                for k in preds[i]:
                    p, _, t, lag = links[k]
                    if t in (2, 3) and ES[p] is not None:
                        c = (EF[p] if t == 2 else ES[p]) + lag
                        if c > ef:
                            ef, w, drv[i] = c, 3, p
                ES[i], EF[i], why[i] = es, max(es, ef), w
                continue
            # its floor: its start above (none for a milestone with predecessors), and today in the forecast
            fl, w = (None if a[7] and preds[i] else PS[i]), 1
            if progress and (fl is None or fl < T):
                fl, w = T, 2
            best, bp = None, -1
            for k in preds[i]:
                p, _, t, lag = links[k]
                if ES[p] is None:
                    continue
                c = (EF[p] if t in (0, 2) else ES[p]) + lag - (d if t in (2, 3) else 0)
                if best is None or c > best:
                    best, bp = c, p
            if bp >= 0 and (fl is None or best > fl or (best == fl and state[bp] != "complete")):
                es, w, drv[i] = best, 3, bp
            else:
                es = fl if fl is not None else T
            if progress and es < T:
                es = T
            ES[i], EF[i], why[i] = es, es + d, w
        return ES, EF, drv, why

    _, EFp, _, _ = forward(False)
    ES, EF, drv, why = forward(True)

    open_ = [i for i in range(n) if state[i] != "complete"]
    PF = max((EF[i] for i in open_), default=max(EF))
    pp = max((a[11] for a in A if a[11] is not None), default=None)
    bf = max((a[9] for a in A if a[9] is not None), default=None)
    # float against the target finish (the planned finish, as a P6 "finish by" date; or the baseline):
    # negative float = how far the activity's chain runs past it
    target = cfg.get("target", "planned")
    TG = (bf if target == "baseline" else pp) or PF
    LF, TF = [None] * n, [None] * n
    for i in reversed(order):
        if state[i] == "complete":
            continue
        lf = TG
        for k in succs[i]:
            _, s, t, lag = links[k]
            if state[s] == "complete" or LF[s] is None:
                continue
            ls = LF[s] - dur[s]
            if t == 0 and state[s] == "notStarted":
                lf = min(lf, ls - lag)
            elif t == 1 and state[s] == "notStarted" and state[i] == "notStarted":
                lf = min(lf, ls - lag + dur[i])
            elif t == 2:
                lf = min(lf, LF[s] - lag)
            elif t == 3 and state[i] == "notStarted":
                lf = min(lf, LF[s] - lag + dur[i])
        LF[i], TF[i] = lf, lf - EF[i]

    for i in range(n):
        A[i][14:22] = [ES[i], EF[i], LF[i], TF[i], drv[i], why[i], EFp[i], dur[i]]
    PL = max(x for x in EFp if x is not None)  # the plan's finish through its own logic

    # the driving path: back from the open activity that sets the forecast finish (no open successor first)
    ends = [i for i in open_ if EF[i] == PF]
    end = min(ends, key=lambda i: (any(state[links[k][1]] != "complete" for k in succs[i]), TF[i] or 0, i)) if ends else None
    path, x, seen_ = [], end, set()
    while x is not None and x >= 0 and x not in seen_:
        seen_.add(x)
        path.append(x)
        x = drv[x]
    path.reverse()
    on_path = set(path)

    def delayed(i):
        a = A[i]
        return state[i] != "complete" and ((state[i] == "notStarted" and a[10] is not None and a[10] < T) or (a[11] is not None and a[11] < T))

    kids: dict[int, list] = {}
    for i in open_:
        if drv[i] >= 0:
            kids.setdefault(drv[i], []).append(i)

    def push(i):  # days today's progress moves its finish, against the plan through its logic
        return EF[i] - EFp[i]

    # a root cause: delayed, and not pushed there by a predecessor that progress has itself pushed
    # down each driver tree at once (a driver comes before what it drives): activities pushed, largest push, on the path
    cnt, mxp, hit = [0] * n, [0] * n, [False] * n
    for i in reversed(order):
        if state[i] == "complete":
            continue
        mxp[i] = max(mxp[i], push(i))
        hit[i] = hit[i] or i in on_path
        d = drv[i]
        if d >= 0:
            cnt[d] += cnt[i] + (push(i) > 0)
            mxp[d] = max(mxp[d], mxp[i])
            hit[d] = hit[d] or hit[i]
    roots = []
    for i in open_:
        if delayed(i) and not (drv[i] >= 0 and push(drv[i]) > 0):
            # [activity, activities it pushes later, the largest push among them (or its own), on the driving path, days its chain runs past the target]
            roots.append([i, cnt[i], mxp[i], 1 if hit[i] else 0, max(0, -TF[i]) if TF[i] is not None else 0])
    roots.sort(key=lambda r: (-r[3], -r[4], -r[1], -(r[2] or 0)))

    lags = [l[3] for l in links if l[3]]
    tcount = Counter(LOGIC_TYPES[l[2]] for l in links)
    has_pred = [bool(preds[i]) for i in range(n)]
    has_succ = [bool(succs[i]) for i in range(n)]
    leaves = [g for g, r in latest.items() if r.get("parent") is not True]
    no_logic = sum(1 for g in leaves if g not in idx)
    oos = sum(1 for p, s, t, _ in links if t == 0 and state[s] != "notStarted" and state[p] != "complete")
    open_work = [i for i in open_ if not A[i][7]]

    def check(key, label, value, base, limit, note, kind="pct"):
        pct = 100.0 * value / base if base else 0.0
        ok = value == 0 if kind == "zero" else pct <= limit
        return {"key": key, "label": label, "n": value, "of": base, "pct": round(pct, 1), "limit": limit, "kind": kind, "ok": ok, "note": note}

    health = [
        check("noPred", "Open activities without a predecessor", sum(1 for i in open_ if not has_pred[i] and A[i][7] != 1), len(open_), 5,
              "start milestones left out; each should hang off earlier work"),
        check("noSucc", "Open activities without a successor", sum(1 for i in open_ if not has_succ[i] and A[i][7] != 2), len(open_), 5,
              "finish milestones left out; an open end lets a delay go unseen"),
        check("leads", "Leads (negative lag)", sum(1 for l in links if l[3] < 0), len(links), 0, "a successor starting before its predecessor allows", "zero"),
        check("lags", "Links with a lag", sum(1 for l in links if l[3] > 0), len(links), 5, "lags hide work and waiting time in the logic"),
        check("fs", "Links that are not finish-to-start", len(links) - tcount["FS"], len(links), 10, "at least 90% FS is the usual target"),
        check("sf", "Start-to-finish links", tcount["SF"], len(links), 0, "rarely right; check each one", "zero"),
        check("highFloat", "Open activities with float over %d days" % high, sum(1 for i in open_ if TF[i] is not None and TF[i] > high), len(open_), 5,
              "usually missing successor logic"),
        check("loops", "Links that close a logic loop", len(loop_links), len(links), 0,
              "left out of this analysis; fix them in the schedule", "zero"),
        check("longDur", "Open activities over %d days long" % long_, sum(1 for i in open_work if dur[i] > long_), len(open_work), 5,
              "long activities are hard to track; consider splitting"),
        check("oos", "Out-of-sequence progress", oos, sum(1 for l in links if l[2] == 0), 0,
              "started or complete while a finish-to-start predecessor is not complete", "zero"),
    ]

    def iso(v):
        return (WBS_EPOCH + timedelta(v)).isoformat() if v is not None else None

    summary = {
        "title": cfg.get("title") or "Critical path & delay impact", "file": "logic.json", "today": today.isoformat(),
        "activities": n, "open": len(open_), "links": len(links), "unknownLinks": unknown, "loops": len(loop_links), "noLogic": no_logic,
        "target": "baseline" if target == "baseline" else "planned", "targetFinish": iso(TG),
        "critical": sum(1 for i in open_ if TF[i] is not None and TF[i] <= 0),
        "negative": sum(1 for i in open_ if TF[i] is not None and TF[i] < 0),
        "nearCritical": sum(1 for i in open_ if TF[i] is not None and 0 < TF[i] <= near),
        "delayed": sum(1 for i in open_ if delayed(i)), "roots": len(roots),
        "pushed": sum(1 for i in open_ if push(i) > 0),
        "path": len(path), "plannedFinish": iso(pp), "baselineFinish": iso(bf), "forecastFinish": iso(PF), "logicFinish": iso(PL),
        "logicSlip": PL - pp if pp is not None else None, "progressSlip": PF - PL,
        "calendarGap": gap,
        "finishSlip": PF - pp if pp is not None else None, "baselineSlip": PF - bf if bf is not None else None,
        "types": {t: tcount[t] for t in LOGIC_TYPES}, "lagLinks": len(lags), "maxLag": max(lags, default=0), "minLag": min(lags, default=0),
        "avgLag": round(sum(lags) / len(lags), 1) if lags else 0, "health": health,
        "nearDays": near, "highFloat": high, "longDuration": long_,
    }
    detail = {"epoch": WBS_EPOCH.isoformat(), "today": T, "columns": LOGIC_ACT, "states": LOGIC_STATES, "types": LOGIC_TYPES, "why": LOGIC_WHY,
              "strings": S, "acts": A, "links": links, "loopLinks": sorted(loop_links), "path": path, "roots": roots, "targetDay": TG}
    return summary, detail


LOGIC_COLUMNS = ["taskId", "name", "group", "parent", "status", "state", "pct", "milestone", "baselineStart", "baselineFinish",
                 "plannedStart", "plannedFinish", "actualStart", "actualFinish", "planLogicFinish", "forecastStart", "forecastFinish",
                 "lateFinish", "totalFloat", "slip", "progressPush", "critical", "onDrivingPath", "setBy", "driverTaskId", "predecessors", "successors"]


def logic_csv_rows(detail: dict) -> list[dict]:
    """One row per activity in the network (data/<key>/scurve/schedule_logic.csv): dates spelled out."""
    A, S, L = detail["acts"], detail["strings"], detail["links"]
    np_, ns = Counter(l[1] for l in L), Counter(l[0] for l in L)
    on = set(detail["path"])

    def iso(v):
        return (WBS_EPOCH + timedelta(v)).isoformat() if v is not None else ""

    out = []
    for i, a in enumerate(A):
        tf = a[17]
        out.append({"taskId": a[0], "name": a[1], "group": S["group"][a[2]], "parent": S["parent"][a[3]], "status": S["status"][a[4]],
                    "state": LOGIC_STATES[a[5]], "pct": a[6], "milestone": ("", "start", "finish")[a[7]],
                    **{k: iso(a[j]) for k, j in (("baselineStart", 8), ("baselineFinish", 9), ("plannedStart", 10), ("plannedFinish", 11),
                                                  ("actualStart", 12), ("actualFinish", 13), ("planLogicFinish", 20), ("forecastStart", 14), ("forecastFinish", 15), ("lateFinish", 16))},
                    "totalFloat": "" if tf is None else tf, "slip": "" if a[5] == 0 or a[11] is None else a[15] - a[11],
                    "progressPush": "" if a[5] == 0 else a[15] - a[20],
                    "critical": "Yes" if tf is not None and tf <= 0 else "", "onDrivingPath": "Yes" if i in on else "",
                    "setBy": LOGIC_WHY[a[19]], "driverTaskId": A[a[18]][0] if a[18] >= 0 else "", "predecessors": np_[i], "successors": ns[i]})
    return out
