"""Cohort definitions on any dataset: the mapping, the criteria, and the SQL.

Pure Python (no database), so every rule here is unit-tested offline. The tools in
mcp_server.py validate with these functions and run the SQL they return.

A MAPPING says where things are in the user's own tables (all optional except patients):

    {"patients":   {"table", "patient_id", "birth_date"?, "sex"?, "attributes"?: [..]},
     "index":      {"table", "patient_id", "date"},
     "conditions": {"table", "patient_id", "code", "vocab"?, "date"?},
     "measures":   [{"name", "table", "patient_id", "value", "date"?,
                     "test_col"?, "test_value"?, "aggregation", "window_days"?}]}

CRITERIA are what a patient must meet, all ANDed, in the order given (that order is the
attrition order):

    {"kind": "condition", "labels": [..], "vocab"?: str, "before_index"?: bool, "exclude"?: bool}
    {"kind": "measure",   "measure": <mapped measure name>, "op": ">", "value": 8.0}
    {"kind": "age",       "min"?: 18, "max"?: 64}
    {"kind": "sex",       "values": [..]}
    {"kind": "attribute", "column": <mapped attribute>, "op": "=", "value": ..}

Nothing has a default: every cut-off, operator, aggregation and window must be given,
because each one is the user's choice. "exclude": true on a condition keeps only patients who
do NOT have it (e.g. no prior cancer before the index date). A patient with no reading for a measure fails that
criterion (missing is never 0). Condition labels are matched exactly as stored in the data;
no codes are invented.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

AGGREGATIONS = {"mean": "AVG", "max": "MAX", "min": "MIN", "count": "COUNT", "latest": None}
OPS = (">", ">=", "<", "<=", "=", "!=")
KINDS = ("condition", "measure", "age", "sex", "attribute")
MIN_COHORT = 20  # below this the result is too small to analyse; the user decides what to do

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FQN = re.compile(r"^[A-Za-z_]\w*\.[A-Za-z_]\w*\.[A-Za-z_]\w*$")


class DefinitionError(ValueError):
    """The mapping or the criteria cannot be used; the message lists every problem."""

    def __init__(self, problems: list[str]):
        super().__init__(" ".join(problems))
        self.problems = problems


# ----------------------------------------------------------------------- dialects

@dataclass(frozen=True)
class Dialect:
    name: str
    days_between: Callable[[str, str], str]   # (start, end) -> whole days end - start
    escape_backslash: bool

    def text(self, value: Any) -> str:
        s = str(value)
        if self.escape_backslash:
            s = s.replace("\\", "\\\\")
        return "'" + s.replace("'", "''") + "'"

    def literal(self, value: Any) -> str:
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        if isinstance(value, (int, float)):
            if not math.isfinite(value):
                raise DefinitionError([f"{value!r} is not a usable number."])
            return repr(value)
        return self.text(value)


DATABRICKS = Dialect("databricks", lambda s, e: f"datediff({e}, {s})", escape_backslash=True)
DUCKDB = Dialect("duckdb", lambda s, e: f"date_diff('day', {s}, {e})", escape_backslash=False)


def ident(name: Any) -> str:
    if not isinstance(name, str) or not _IDENT.match(name):
        raise DefinitionError([f"{name!r} is not a plain column name."])
    return name


def table(name: Any) -> str:
    if not isinstance(name, str) or not _FQN.match(name):
        raise DefinitionError([f"{name!r} is not a catalog.schema.table name."])
    return name


# ------------------------------------------------------------------------ mapping

def mapping_columns(mapping: dict) -> dict[str, set[str]]:
    """{table: columns} for every mapped column, to check against the schema."""
    need: dict[str, set[str]] = {}

    def add(tbl: str, *cols: Any) -> None:
        need.setdefault(tbl, set()).update(c for c in cols if c)

    p = mapping["patients"]
    add(p["table"], p["patient_id"], p.get("birth_date"), p.get("sex"), *p.get("attributes", []))
    if mapping.get("index"):
        i = mapping["index"]
        add(i["table"], i["patient_id"], i["date"])
    if mapping.get("conditions"):
        c = mapping["conditions"]
        add(c["table"], c["patient_id"], c["code"], c.get("vocab"), c.get("date"))
    for m in mapping.get("measures", []):
        add(m["table"], m["patient_id"], m["value"], m.get("date"), m.get("test_col"))
    return need


def mapping_problems(mapping: Any, schema: dict[str, list[str]] | None = None) -> list[str]:
    """Every problem with a mapping (empty list = usable). `schema`: {table: [columns]}."""
    if not isinstance(mapping, dict) or not isinstance(mapping.get("patients"), dict):
        return ["The mapping needs a 'patients' entry: the table with one row per patient."]
    problems: list[str] = []
    names: set[str] = set()
    for m in mapping.get("measures", []) or []:
        if not isinstance(m, dict):
            problems.append("Each measure must be an object.")
            continue
        name = m.get("name")
        if not isinstance(name, str) or not _IDENT.match(name):
            problems.append(f"Measure name {name!r} must be a plain name, e.g. hba1c_value.")
        elif name in names:
            problems.append(f"Measure name {name!r} is used twice.")
        names.add(name)
        if m.get("aggregation") not in AGGREGATIONS:
            problems.append(f"Measure {name!r}: how to combine repeated readings is the user's "
                            f"choice; give aggregation as one of {sorted(AGGREGATIONS)}.")
        if bool(m.get("test_col")) != bool(m.get("test_value")):
            problems.append(f"Measure {name!r}: give both test_col and test_value, or neither.")
        if m.get("aggregation") == "latest" and not m.get("date"):
            problems.append(f"Measure {name!r}: 'latest' needs the reading's date column.")
        win = m.get("window_days")
        if win is not None:
            ok = (isinstance(win, list) and len(win) == 2
                  and all(isinstance(v, int) and not isinstance(v, bool) for v in win)
                  and win[0] <= win[1])
            if not ok:
                problems.append(f"Measure {name!r}: window_days must be [from, to] whole days, from <= to.")
            if not mapping.get("index"):
                problems.append(f"Measure {name!r}: a window is counted from an index date; map 'index'.")
            if not m.get("date"):
                problems.append(f"Measure {name!r}: a window needs the reading's date column.")
    try:
        need = mapping_columns(mapping)
        for tbl, cols in need.items():
            table(tbl)
            for col in cols:
                ident(col)
    except KeyError as e:
        return [*problems, f"The mapping is missing {e.args[0]!r}."]
    except DefinitionError as e:
        return problems + e.problems
    if schema is not None:
        for tbl, cols in sorted(need.items()):
            have = {c.lower() for c in schema.get(tbl, [])}
            if not have:
                problems.append(f"Table {tbl} was not found.")
                continue
            missing = sorted(c for c in cols if c.lower() not in have)
            if missing:
                problems.append(f"Table {tbl} has no column {', '.join(missing)}.")
    return problems


def describe_mapping(mapping: dict) -> list[str]:
    """The mapping in plain words, one line per part, to show the user."""
    p = mapping["patients"]
    extra = [f"birth date `{p['birth_date']}`" if p.get("birth_date") else "",
             f"sex `{p['sex']}`" if p.get("sex") else "",
             f"attributes {', '.join(p['attributes'])}" if p.get("attributes") else ""]
    lines = [f"Patients: `{p['table']}`, id `{p['patient_id']}`"
             + "".join(f", {e}" for e in extra if e)]
    if mapping.get("index"):
        i = mapping["index"]
        lines.append(f"Index date: `{i['table']}.{i['date']}` (patients not in that table have none)")
    if mapping.get("conditions"):
        c = mapping["conditions"]
        lines.append(f"Conditions: `{c['table']}.{c['code']}`, matched exactly as stored"
                     + (f", vocabulary `{c['vocab']}`" if c.get("vocab") else ""))
    for m in mapping.get("measures", []):
        test = f" where `{m['test_col']}` = '{m['test_value']}'" if m.get("test_col") else ""
        win = (f", days {m['window_days'][0]} to {m['window_days'][1]} from the index date"
               if m.get("window_days") is not None else ", all readings")
        lines.append(f"Measure `{m['name']}`: {m['aggregation']} of `{m['table']}.{m['value']}`"
                     f"{test}{win}; no reading means the patient fails it")
    return lines


# ----------------------------------------------------------------------- criteria

def criteria_problems(criteria: Any, mapping: dict) -> list[str]:
    if not isinstance(criteria, list) or not criteria:
        return ["Give at least one criterion."]
    problems: list[str] = []
    measures = {m.get("name") for m in mapping.get("measures", []) or []}
    attributes = set(mapping["patients"].get("attributes", []) or [])
    for n, c in enumerate(criteria, 1):
        where = f"Criterion {n}"
        if not isinstance(c, dict) or c.get("kind") not in KINDS:
            problems.append(f"{where}: kind must be one of {', '.join(KINDS)}.")
            continue
        kind = c["kind"]
        if kind == "condition":
            if not mapping.get("conditions"):
                problems.append(f"{where}: map a 'conditions' table first.")
            labels = c.get("labels")
            if not (isinstance(labels, list) and labels and all(isinstance(x, str) and x for x in labels)):
                problems.append(f"{where}: labels must be a non-empty list, exactly as stored in the data.")
            if c.get("vocab") and not (mapping.get("conditions") or {}).get("vocab"):
                problems.append(f"{where}: a vocab was given but no vocabulary column is mapped.")
            if c.get("before_index") and not (mapping.get("index") and (mapping.get("conditions") or {}).get("date")):
                problems.append(f"{where}: before_index needs an index date and the condition's date column.")
            if "exclude" in c and not isinstance(c["exclude"], bool):
                problems.append(f"{where}: exclude must be true or false.")
        elif c.get("exclude"):
            problems.append(f"{where}: only condition criteria can be exclusions.")
        elif kind in ("measure", "attribute"):
            key = "measure" if kind == "measure" else "column"
            known = measures if kind == "measure" else attributes
            if c.get(key) not in known:
                problems.append(f"{where}: {key} must be one of the mapped {kind}s ({', '.join(sorted(known)) or 'none'}).")
            if c.get("op") not in OPS:
                problems.append(f"{where}: the operator is the user's choice; give op as one of {', '.join(OPS)}.")
            value = c.get("value")
            if kind == "measure" and not (isinstance(value, (int, float)) and not isinstance(value, bool)):
                problems.append(f"{where}: the cut-off is the user's choice; give value as a number.")
            if kind == "attribute" and not isinstance(value, (str, int, float)):
                problems.append(f"{where}: give value as text or a number.")
        elif kind == "age":
            if not mapping["patients"].get("birth_date"):
                problems.append(f"{where}: map the patients' birth date first.")
            lo, hi = c.get("min"), c.get("max")
            if lo is None and hi is None:
                problems.append(f"{where}: give min, max or both.")
            for v in (lo, hi):
                if v is not None and not (isinstance(v, (int, float)) and not isinstance(v, bool)):
                    problems.append(f"{where}: min and max must be numbers.")
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo > hi:
                problems.append(f"{where}: min is above max.")
        elif kind == "sex":
            if not mapping["patients"].get("sex"):
                problems.append(f"{where}: map the patients' sex column first.")
            vals = c.get("values")
            if not (isinstance(vals, list) and vals and all(isinstance(v, str) for v in vals)):
                problems.append(f"{where}: values must be a non-empty list, exactly as stored in the data.")
    return problems


def describe_criterion(c: dict, mapping: dict) -> str:
    kind = c["kind"]
    if kind == "condition":
        s = ("does NOT have " if c.get("exclude") else "has ") + " or ".join(f"'{x}'" for x in c["labels"])
        if c.get("vocab"):
            s += f" ({c['vocab']})"
        return s + (" before the index date" if c.get("before_index") else "")
    if kind == "measure":
        return f"{c['measure']} {c['op']} {c['value']}"
    if kind == "attribute":
        return f"{c['column']} {c['op']} {c['value']!r}"
    if kind == "sex":
        return "sex is " + " or ".join(f"'{v}'" for v in c["values"])
    at = "at the index date" if mapping.get("index") else "today"
    if c.get("min") is not None and c.get("max") is not None:
        return f"aged {c['min']} to {c['max']} {at}"
    return f"aged {c['min']}+ {at}" if c.get("min") is not None else f"aged up to {c['max']} {at}"


def definition_code(mapping: dict, criteria: list) -> str:
    """A short fingerprint of exactly this definition. build_cohort needs it, so a cohort is
    only built from a definition the user was shown in a preview."""
    blob = json.dumps({"mapping": mapping, "criteria": criteria}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:10]


def validate(mapping: Any, criteria: Any) -> None:
    problems = mapping_problems(mapping)
    if not problems:
        problems = criteria_problems(criteria, mapping)
    if problems:
        raise DefinitionError(problems)


# ---------------------------------------------------------------------------- SQL

def _measure_sql(m: dict, index: dict | None, d: Dialect) -> str:
    pid, val = ident(m["patient_id"]), ident(m["value"])
    where = []
    if m.get("test_col"):
        where.append(f"r.{ident(m['test_col'])} = {d.text(m['test_value'])}")
    join = ""
    if m.get("window_days") is not None:
        lo, hi = (int(v) for v in m["window_days"])
        join = f" JOIN {table(index['table'])} x ON r.{pid} = x.{ident(index['patient_id'])}"
        where.append(f"{d.days_between('x.' + ident(index['date']), 'r.' + ident(m['date']))} "
                     f"BETWEEN {lo} AND {hi}")
    agg = (f"max_by(r.{val}, r.{ident(m['date'])})" if m["aggregation"] == "latest"
           else f"{AGGREGATIONS[m['aggregation']]}(r.{val})")
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    return (f"SELECT r.{pid} AS patient_id, {agg} AS {ident(m['name'])} "
            f"FROM {table(m['table'])} r{join}{cond} GROUP BY r.{pid}")


def base_sql(mapping: dict, d: Dialect) -> str:
    """One row per patient: id, demographics, index date and each measure's value."""
    p = mapping["patients"]
    pid = ident(p["patient_id"])
    cols = [f"p.{pid} AS patient_id"]
    if p.get("birth_date"):
        cols.append(f"p.{ident(p['birth_date'])} AS birth_date")
    if p.get("sex"):
        cols.append(f"p.{ident(p['sex'])} AS sex")
    cols += [f"p.{ident(a)} AS {ident(a)}" for a in p.get("attributes", []) or []]
    joins = []
    index = mapping.get("index")
    if index:
        cols.append(f"x.{ident(index['date'])} AS index_date")
        joins.append(f"LEFT JOIN {table(index['table'])} x ON p.{pid} = x.{ident(index['patient_id'])}")
    for k, m in enumerate(mapping.get("measures", []) or []):
        cols.append(f"m{k}.{ident(m['name'])}")
        joins.append(f"LEFT JOIN ({_measure_sql(m, index, d)}) m{k} ON p.{pid} = m{k}.patient_id")
    return (f"SELECT {', '.join(cols)}\n  FROM {table(p['table'])} p"
            + "".join(f"\n  {j}" for j in joins))


def predicate(c: dict, mapping: dict, d: Dialect) -> str:
    """SQL that is TRUE when patient row `b` meets criterion c (NULL never passes)."""
    kind = c["kind"]
    if kind == "condition":
        m = mapping["conditions"]
        labels = ", ".join(d.text(x) for x in c["labels"])
        parts = [f"c.{ident(m['patient_id'])} = b.patient_id", f"c.{ident(m['code'])} IN ({labels})"]
        if c.get("vocab"):
            parts.append(f"c.{ident(m['vocab'])} = {d.text(c['vocab'])}")
        if c.get("before_index"):
            parts.append(f"c.{ident(m['date'])} < b.index_date")
        exists = f"EXISTS (SELECT 1 FROM {table(m['table'])} c WHERE {' AND '.join(parts)})"
        return f"NOT {exists}" if c.get("exclude") else exists
    if kind == "measure":
        return f"COALESCE(b.{ident(c['measure'])} {c['op']} {d.literal(c['value'])}, FALSE)"
    if kind == "attribute":
        return f"COALESCE(b.{ident(c['column'])} {c['op']} {d.literal(c['value'])}, FALSE)"
    if kind == "sex":
        return f"COALESCE(b.sex IN ({', '.join(d.text(v) for v in c['values'])}), FALSE)"
    ref = "b.index_date" if mapping.get("index") else "current_date"
    age = f"FLOOR({d.days_between('b.birth_date', ref)} / 365.25)"
    parts = []
    if c.get("min") is not None:
        parts.append(f"{age} >= {d.literal(c['min'])}")
    if c.get("max") is not None:
        parts.append(f"{age} <= {d.literal(c['max'])}")
    return f"COALESCE({' AND '.join(parts)}, FALSE)"


def attrition_sql(mapping: dict, criteria: list, d: Dialect) -> str:
    """One row: all patients, then patients left after each criterion, then (for each measure
    criterion) how many of the patients still in at that step had no reading."""
    preds = [predicate(c, mapping, d) for c in criteria]
    cols = ["COUNT(DISTINCT b.patient_id) AS n0"]
    for k in range(len(preds)):
        cols.append(f"COUNT(DISTINCT CASE WHEN {' AND '.join(preds[:k + 1])} THEN b.patient_id END) AS n{k + 1}")
    for k, c in enumerate(criteria):
        if c["kind"] == "measure":
            before = " AND ".join(preds[:k]) or "TRUE"
            cols.append(f"COUNT(DISTINCT CASE WHEN {before} AND b.{ident(c['measure'])} IS NULL "
                        f"THEN b.patient_id END) AS missing{k + 1}")
    select = ",\n       ".join(cols)  # outside the f-string: Python 3.11 (Databricks Apps)
    return f"WITH b AS (\n{base_sql(mapping, d)}\n)\nSELECT {select}\nFROM b"


def cohort_select(mapping: dict, criteria: list, d: Dialect) -> str:
    where = "\n   AND ".join(predicate(c, mapping, d) for c in criteria)
    return f"WITH b AS (\n{base_sql(mapping, d)}\n)\nSELECT DISTINCT b.patient_id\n  FROM b\n WHERE {where}"


def build_sql(mapping: dict, criteria: list, output_table: str, d: Dialect) -> str:
    return f"CREATE OR REPLACE TABLE {table(output_table)} AS\n{cohort_select(mapping, criteria, d)}"


def verify_sql(mapping: dict, criteria: list, output_table: str, d: Dialect) -> str:
    """Patients in the table but not the definition, and the reverse: both must be 0."""
    q = cohort_select(mapping, criteria, d)
    out = table(output_table)
    return (f"WITH q AS ({q})\nSELECT\n"
            f"  (SELECT COUNT(*) FROM (SELECT patient_id FROM {out} EXCEPT SELECT patient_id FROM q) x) AS extra,\n"
            f"  (SELECT COUNT(*) FROM (SELECT patient_id FROM q EXCEPT SELECT patient_id FROM {out}) y) AS missing,\n"
            f"  (SELECT COUNT(*) FROM {out}) AS n")


_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def grant_read_sql(output_table: str, email: str) -> str | None:
    """GRANT SELECT on a new cohort table to the user who built it (the app owns the table,
    so without this they cannot read it). None if the address does not look like one."""
    if not isinstance(email, str) or not _EMAIL.match(email):
        return None
    return f"GRANT SELECT ON TABLE {table(output_table)} TO `{email}`"


def choices(mapping: dict, criteria: list) -> list[str]:
    """Every definitional choice in this definition, in plain words, for the user to confirm."""
    out = []
    used = {c.get("measure") for c in criteria if c.get("kind") == "measure"}
    for m in mapping.get("measures", []) or []:
        if m.get("name") not in used:
            continue
        win = (f"days {m['window_days'][0]} to {m['window_days'][1]} from the index date"
               if m.get("window_days") is not None else "all readings, any date")
        out.append(f"{m['name']}: readings combined by {m['aggregation']}, over {win}")
    for c in criteria:
        if c["kind"] in ("measure", "age", "attribute"):
            out.append(f"cut-off: {describe_criterion(c, mapping)}")
        if c["kind"] == "condition" and c.get("exclude"):
            out.append(f"exclusion: {describe_criterion(c, mapping)}")
    return out


def labels_present_sql(c: dict, mapping: dict, d: Dialect) -> str:
    m = mapping["conditions"]
    labels = ", ".join(d.text(x) for x in c["labels"])
    extra = f" AND {ident(m['vocab'])} = {d.text(c['vocab'])}" if c.get("vocab") else ""
    return (f"SELECT DISTINCT {ident(m['code'])} FROM {table(m['table'])} "
            f"WHERE {ident(m['code'])} IN ({labels}){extra}")
