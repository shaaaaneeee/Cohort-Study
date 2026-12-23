"""The study table: one row per cohort patient, ready for the study tools.

Pure Python (no database). It turns a built cohort into the table define_study reads:

    patient_id | study_group | index_date | age_at_index | sex | <attributes> |
    <condition flags> | prior_events | outcome

Every value comes from the user's own tables, named in the SPEC that travels with each call:

    {"cohort_table": "cat.sch.cohort",            # from build_cohort (column patient_id)
     "mapping": {...},                             # the cohort's mapping: patients, conditions
     "intervention": {"table", "patient_id", "date"},   # members and their start date
     "comparator_index": {"fixed_date": "YYYY-MM-DD"}   # time zero for everyone else, or
                       | {"table", "patient_id", "date"},
     "outcome": {"name", "table", "patient_id", "date", "test_col"?, "test_value"?,
                 "window_days": [from, to], "type": "binary" | "count"},
     "covariates": {"age": bool, "sex": bool, "attributes": [..],
                    "conditions": [{"name", "labels": [..]}],
                    "prior_events_days": int | None}}

Time zero is the index date. Every covariate is measured strictly BEFORE it and the outcome
only ON or AFTER it (rwe-cohortstudy guardrail 1), so nothing post-treatment leaks in.
None of the choices has a default: the comparator's time zero, the outcome window and the
look-back are the user's.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Any

from app.cohort import Dialect, ident, table

GROUPS = ("intervention", "comparator")
OUTCOME_TYPES = ("binary", "count")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _src_problems(src: Any, what: str, need_date: bool = True) -> list[str]:
    if not isinstance(src, dict):
        return [f"{what} needs {{table, patient_id{', date' if need_date else ''}}}."]
    out = []
    try:
        table(src.get("table"))
        ident(src.get("patient_id"))
        if need_date:
            ident(src.get("date"))
    except Exception as e:  # DefinitionError carries the message
        out.append(f"{what}: {e}")
    return out


def problems(spec: Any) -> list[str]:
    """Every problem with a study-table spec (empty list = usable)."""
    if not isinstance(spec, dict):
        return ["spec must be an object."]
    out: list[str] = []
    try:
        table(spec.get("cohort_table"))
    except Exception:
        out.append("cohort_table must be the catalog.schema.table that build_cohort created.")
    mapping = spec.get("mapping")
    if not isinstance(mapping, dict) or not isinstance(mapping.get("patients"), dict):
        out.append("mapping is required: the same mapping the cohort was built with.")
        mapping = {"patients": {}}
    out += _src_problems(spec.get("intervention"),
                         "intervention (the table listing intervention patients and their start date)")
    ci = spec.get("comparator_index")
    if isinstance(ci, dict) and ci.get("fixed_date") and ci.get("table"):
        out.append("comparator_index: give either fixed_date or {table, patient_id, date}, not both.")
    elif isinstance(ci, dict) and "fixed_date" in ci:
        fd = ci["fixed_date"]
        ok = isinstance(fd, str) and _DATE.match(fd)
        if ok:
            try:
                date.fromisoformat(fd)
            except ValueError:
                ok = False
        if not ok:
            out.append("comparator_index.fixed_date must be a date as YYYY-MM-DD.")
    elif isinstance(ci, dict) and "table" in ci:
        out += _src_problems(ci, "comparator_index")
    else:
        out.append("comparator_index is the user's choice: time zero for comparator patients, "
                   "either {fixed_date: 'YYYY-MM-DD'} or {table, patient_id, date}. Ask; do not choose.")
    o = spec.get("outcome")
    out += _src_problems(o, "outcome (the events table, e.g. ED attendances)")
    if isinstance(o, dict):
        try:
            ident(o.get("name"))
        except Exception:
            out.append("outcome.name must be a plain column name, e.g. any_ed_12m.")
        if o.get("type") not in OUTCOME_TYPES:
            out.append(f"outcome.type is the user's choice: one of {list(OUTCOME_TYPES)}.")
        if bool(o.get("test_col")) != bool(o.get("test_value")):
            out.append("outcome: give both test_col and test_value, or neither.")
        if o.get("test_col"):
            try:
                ident(o["test_col"])
            except Exception as e:
                out.append(f"outcome: {e}")
        win = o.get("window_days")
        ok = (isinstance(win, list) and len(win) == 2
              and all(isinstance(v, int) and not isinstance(v, bool) for v in win) and 0 <= win[0] <= win[1])
        if not ok:
            out.append("outcome.window_days is the user's choice: [from, to] whole days after the "
                       "index date, from >= 0 (the outcome is never counted before time zero).")
    cov = spec.get("covariates")
    if not isinstance(cov, dict):
        out.append("covariates is required: {age, sex, attributes, conditions, prior_events_days}.")
        return out
    p = mapping["patients"]
    if cov.get("age") and not p.get("birth_date"):
        out.append("covariates.age needs the patients' birth date in the mapping.")
    if cov.get("sex") and not p.get("sex"):
        out.append("covariates.sex needs the patients' sex column in the mapping.")
    attrs = set(p.get("attributes", []) or [])
    for a in cov.get("attributes", []) or []:
        if a not in attrs:
            out.append(f"covariates.attributes: {a!r} is not a mapped attribute ({sorted(attrs) or 'none'}).")
    conds = cov.get("conditions", []) or []
    cm = mapping.get("conditions") or {}
    if conds and not (cm.get("date") or cm.get("year")):
        out.append("Condition covariates need the conditions table's date column (or, if only the "
                   "year is stored, its year column as 'year') in the mapping, so only diagnoses "
                   "before the index date count.")
    if conds and cm.get("year") and not cm.get("date"):
        try:
            ident(cm["year"])
        except Exception as e:
            out.append(f"conditions.year: {e}")
    names = {"patient_id", "study_group", "index_date", "age_at_index", "sex", "prior_events",
             *(cov.get("attributes", []) or [])}
    if isinstance(o, dict) and isinstance(o.get("name"), str):
        names.add(o["name"])
    for c in conds:
        ok = isinstance(c, dict) and isinstance(c.get("labels"), list) and c["labels"] \
            and all(isinstance(x, str) and x for x in c["labels"])
        try:
            ident(c.get("name"))
        except Exception:
            ok = False
        if not ok:
            out.append("Each condition covariate needs {name, labels: [labels exactly as stored]}.")
        elif c["name"] in names:
            out.append(f"Covariate name {c['name']!r} is used twice.")
        else:
            names.add(c["name"])
    pe = cov.get("prior_events_days")
    if pe is not None and not (isinstance(pe, int) and not isinstance(pe, bool) and pe > 0):
        out.append("covariates.prior_events_days is a look-back in whole days (> 0), or null.")
    return out


def code(spec: dict) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, default=str).encode()).hexdigest()[:10]


def covariate_columns(spec: dict) -> list[str]:
    """The covariate columns the table will have, for define_study."""
    cov = spec["covariates"]
    cols = []
    if cov.get("age"):
        cols.append("age_at_index")
    if cov.get("sex"):
        cols.append("sex")
    cols += list(cov.get("attributes", []) or [])
    cols += [c["name"] for c in cov.get("conditions", []) or []]
    if cov.get("prior_events_days"):
        cols.append("prior_events")
    return cols


def describe(spec: dict) -> list[str]:
    i, o, ci, cov = spec["intervention"], spec["outcome"], spec["comparator_index"], spec["covariates"]
    comp = (f"comparator time zero: the fixed date {ci['fixed_date']}" if "fixed_date" in ci
            else f"comparator time zero: `{ci['table']}.{ci['date']}` (comparators without one are excluded)")
    test = f" where `{o['test_col']}` = '{o['test_value']}'" if o.get("test_col") else ""
    lines = [
        f"Patients: everyone in `{spec['cohort_table']}`",
        f"Intervention: patients in `{i['table']}`; time zero = their `{i['date']}` (earliest)",
        comp.capitalize(),
        f"Outcome `{o['name']}`: {'any' if o['type'] == 'binary' else 'number of'} events in "
        f"`{o['table']}`{test}, days {o['window_days'][0]} to {o['window_days'][1]} after time zero",
        "Covariates (all measured before time zero): " + (", ".join(covariate_columns(spec)) or "none"),
    ]
    if cov.get("prior_events_days"):
        lines.append(f"prior_events: events in `{o['table']}` in the {cov['prior_events_days']} days before time zero")
    return lines


def choices(spec: dict) -> list[str]:
    ci, o, cov = spec["comparator_index"], spec["outcome"], spec["covariates"]
    out = [
        f"Intervention group: patients in {spec['intervention']['table']}",
        ("Comparator time zero: " + (ci["fixed_date"] if "fixed_date" in ci else f"{ci['table']}.{ci['date']}")),
        f"Outcome window: days {o['window_days'][0]} to {o['window_days'][1]} after time zero, as {o['type']}",
        "Baseline covariates: " + (", ".join(covariate_columns(spec)) or "none"),
    ]
    if cov.get("prior_events_days"):
        out.append(f"Look-back for prior events: {cov['prior_events_days']} days")
    return out


def _group_sql(spec: dict, d: Dialect) -> str:
    i, ci = spec["intervention"], spec["comparator_index"]
    if "fixed_date" in ci:
        comp_join, comp_date = "", f"DATE {d.text(ci['fixed_date'])}"
    else:
        comp_join = (f"\n    LEFT JOIN (SELECT {ident(ci['patient_id'])} AS pid, MIN({ident(ci['date'])}) AS d "
                     f"FROM {table(ci['table'])} GROUP BY {ident(ci['patient_id'])}) k ON k.pid = c.patient_id")
        comp_date = "k.d"
    return (f"SELECT c.patient_id,\n"
            f"         CASE WHEN t.pid IS NOT NULL THEN 'intervention' ELSE 'comparator' END AS study_group,\n"
            f"         CASE WHEN t.pid IS NOT NULL THEN t.d ELSE {comp_date} END AS index_date\n"
            f"    FROM (SELECT DISTINCT patient_id FROM {table(spec['cohort_table'])}) c\n"
            f"    LEFT JOIN (SELECT {ident(i['patient_id'])} AS pid, MIN({ident(i['date'])}) AS d "
            f"FROM {table(i['table'])} GROUP BY {ident(i['patient_id'])}) t ON t.pid = c.patient_id"
            f"{comp_join}")


def select_sql(spec: dict, d: Dialect) -> str:
    """The study table as a SELECT (one row per cohort patient with a time zero)."""
    mapping, o, cov = spec["mapping"], spec["outcome"], spec["covariates"]
    p = mapping["patients"]
    ctes = [f"g AS (\n  {_group_sql(spec, d)}\n)"]
    cols = ["g.patient_id", "g.study_group", "g.index_date"]
    joins = []
    if cov.get("age") or cov.get("sex") or cov.get("attributes"):
        joins.append(f"LEFT JOIN {table(p['table'])} p ON p.{ident(p['patient_id'])} = g.patient_id")
    if cov.get("age"):
        cols.append(f"FLOOR({d.days_between('p.' + ident(p['birth_date']), 'g.index_date')} / 365.25) AS age_at_index")
    if cov.get("sex"):
        cols.append(f"p.{ident(p['sex'])} AS sex")
    cols += [f"p.{ident(a)} AS {ident(a)}" for a in cov.get("attributes", []) or []]
    for k, c in enumerate(cov.get("conditions", []) or []):
        m = mapping["conditions"]
        labels = ", ".join(d.text(x) for x in c["labels"])
        # Only the year stored: a diagnosis counts if its year is before the index date's year
        # (a same-year diagnosis is not counted, since it may come after time zero).
        before = (f"x.{ident(m['date'])} < g.index_date" if m.get("date")
                  else f"x.{ident(m['year'])} < EXTRACT(YEAR FROM g.index_date)")
        ctes.append(
            f"c{k} AS (\n  SELECT g.patient_id, MAX(CASE WHEN x.{ident(m['code'])} IN ({labels}) "
            f"AND {before} THEN 1 ELSE 0 END) AS v\n"
            f"    FROM g LEFT JOIN {table(m['table'])} x ON x.{ident(m['patient_id'])} = g.patient_id\n"
            f"   GROUP BY g.patient_id\n)")
        joins.append(f"LEFT JOIN c{k} ON c{k}.patient_id = g.patient_id")
        cols.append(f"COALESCE(c{k}.v, 0) AS {ident(c['name'])}")
    lo, hi = (int(v) for v in o["window_days"])
    days = d.days_between("g.index_date", f"e.{ident(o['date'])}")
    test = f" AND e.{ident(o['test_col'])} = {d.text(o['test_value'])}" if o.get("test_col") else ""
    ev = [f"SUM(CASE WHEN {days} BETWEEN {lo} AND {hi} THEN 1 ELSE 0 END) AS n_out"]
    if cov.get("prior_events_days"):
        ev.append(f"SUM(CASE WHEN {days} BETWEEN -{int(cov['prior_events_days'])} AND -1 THEN 1 ELSE 0 END) AS n_prior")
    ctes.append(
        f"e AS (\n  SELECT g.patient_id, {', '.join(ev)}\n"
        f"    FROM g LEFT JOIN {table(o['table'])} e ON e.{ident(o['patient_id'])} = g.patient_id{test}\n"
        f"   GROUP BY g.patient_id\n)")
    joins.append("LEFT JOIN e ON e.patient_id = g.patient_id")
    if cov.get("prior_events_days"):
        cols.append("COALESCE(e.n_prior, 0) AS prior_events")
    out = ("CASE WHEN COALESCE(e.n_out, 0) > 0 THEN 1 ELSE 0 END" if o["type"] == "binary"
           else "COALESCE(e.n_out, 0)")
    cols.append(f"{out} AS {ident(o['name'])}")
    return (f"WITH {', '.join(ctes)}\nSELECT {', '.join(cols)}\n  FROM g\n  "
            + "\n  ".join(joins) + "\n WHERE g.index_date IS NOT NULL")


def preview_sql(spec: dict, d: Dialect) -> str:
    """Per group: patients, outcome mean, and (once) cohort patients with no time zero."""
    name = ident(spec["outcome"]["name"])
    # The outer CTE names must differ from the inner ones (g, c0.., e): Spark refuses a nested
    # CTE that reuses an outer name.
    return (f"WITH s AS ({select_sql(spec, d)}),\n tz AS (\n  {_group_sql(spec, d)}\n)\n"
            f"SELECT s.study_group, COUNT(*) AS patients, AVG(CAST(s.{name} AS DOUBLE)) AS outcome_mean,\n"
            f"       (SELECT COUNT(*) FROM tz WHERE tz.index_date IS NULL) AS no_time_zero\n"
            f"  FROM s GROUP BY s.study_group")


def build_sql(spec: dict, output_table: str, d: Dialect) -> str:
    return f"CREATE OR REPLACE TABLE {table(output_table)} AS\n{select_sql(spec, d)}"


def verify_sql(spec: dict, output_table: str, d: Dialect) -> str:
    q = select_sql(spec, d)
    out = table(output_table)
    return (f"WITH q AS ({q})\nSELECT\n"
            f"  (SELECT COUNT(*) FROM (SELECT patient_id FROM {out} EXCEPT SELECT patient_id FROM q) x) AS extra,\n"
            f"  (SELECT COUNT(*) FROM (SELECT patient_id FROM q EXCEPT SELECT patient_id FROM {out}) y) AS missing,\n"
            f"  (SELECT COUNT(*) FROM {out}) AS n")


def required_columns(spec: dict) -> dict[str, set[str]]:
    """{table: columns} the study table reads, to check against the schema."""
    need: dict[str, set[str]] = {}

    def add(tbl: str, *cols: Any) -> None:
        need.setdefault(tbl, set()).update(c for c in cols if c)

    add(spec["cohort_table"], "patient_id")
    i = spec["intervention"]
    add(i["table"], i["patient_id"], i["date"])
    ci = spec["comparator_index"]
    if "fixed_date" not in ci:
        add(ci["table"], ci["patient_id"], ci["date"])
    o = spec["outcome"]
    add(o["table"], o["patient_id"], o["date"], o.get("test_col"))
    cov, mapping = spec["covariates"], spec["mapping"]
    p = mapping["patients"]
    if cov.get("age"):
        add(p["table"], p["patient_id"], p["birth_date"])
    if cov.get("sex"):
        add(p["table"], p["patient_id"], p["sex"])
    for a in cov.get("attributes", []) or []:
        add(p["table"], p["patient_id"], a)
    if cov.get("conditions"):
        m = mapping["conditions"]
        add(m["table"], m["patient_id"], m["code"], m.get("date") or m.get("year"))
    return need
