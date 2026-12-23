"""The study-table tools over HTTP on a small DuckDB dataset whose right answers are known, then
the study tools on the table they build."""

from __future__ import annotations

import json

import duckdb
import pytest
from fastapi.testclient import TestClient

from app import cohort as cd
from app import study_table as st
from app.config import Settings
from app.main import create_app

S = "workspace.cohort"

# Members m1-m3 enrol 2023-03-01; c1-c3 are comparators (time zero = a date the user gives).
# m1: diabetes diagnosed 2022 (before), ED on 2023-04-01 (after, in window), ED 2023-01-10 (prior)
# m2: diabetes diagnosed 2023-06-01 (AFTER time zero: must not count as baseline)
# m3: no ED at all
# c1: ED on 2023-01-15 = 14 days after its time zero 2023-01-01 (in window)
# c2: ED on 2024-06-01 = outside a 365-day window
# c3: ED 2022-12-01 = before time zero (prior only, never the outcome)
SEED = f"""
ATTACH ':memory:' AS workspace; CREATE SCHEMA {S};
CREATE TABLE {S}.patients (pid VARCHAR, dob DATE, gender VARCHAR, region VARCHAR);
INSERT INTO {S}.patients VALUES
 ('m1','1960-01-01','F','North'),('m2','1970-03-01','M','South'),('m3','1980-03-01','F','North'),
 ('c1','1960-01-01','M','North'),('c2','1975-01-01','F','South'),('c3','1985-01-01','M','North');
CREATE TABLE {S}.members (pid VARCHAR, enrolled DATE);
INSERT INTO {S}.members VALUES ('m1','2023-03-01'),('m2','2023-03-01'),('m3','2023-03-01'),
 ('m1','2023-09-01');
CREATE TABLE {S}.dx (pid VARCHAR, label VARCHAR, dx_date DATE);
INSERT INTO {S}.dx VALUES ('m1','diabetes','2022-01-01'),('m2','diabetes','2023-06-01'),
 ('c1','diabetes','2020-01-01');
CREATE TABLE {S}.ed (pid VARCHAR, seen DATE, kind VARCHAR);
INSERT INTO {S}.ed VALUES ('m1','2023-04-01','ED'),('m1','2023-01-10','ED'),('m1','2023-05-01','clinic'),
 ('c1','2023-01-15','ED'),('c2','2024-06-01','ED'),('c3','2022-12-01','ED');
CREATE TABLE {S}.my_cohort AS SELECT pid AS patient_id FROM {S}.patients;
"""

MAPPING = {"patients": {"table": f"{S}.patients", "patient_id": "pid", "birth_date": "dob",
                        "sex": "gender", "attributes": ["region"]},
           "conditions": {"table": f"{S}.dx", "patient_id": "pid", "code": "label", "date": "dx_date"}}

SPEC = {"cohort_table": f"{S}.my_cohort", "mapping": MAPPING,
        "intervention": {"table": f"{S}.members", "patient_id": "pid", "date": "enrolled"},
        "comparator_index": {"fixed_date": "2023-01-01"},
        "outcome": {"name": "any_ed_12m", "table": f"{S}.ed", "patient_id": "pid", "date": "seen",
                    "test_col": "kind", "test_value": "ED", "window_days": [0, 365], "type": "binary"},
        "covariates": {"age": True, "sex": True, "attributes": ["region"],
                       "conditions": [{"name": "diabetes", "labels": ["diabetes"]}],
                       "prior_events_days": 365}}


@pytest.fixture
def call():
    con = duckdb.connect()
    con.execute(SEED)

    def run(sql):
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        return cols, (cur.fetchall() if cur.description else [])

    client = TestClient(create_app(Settings(log_format="text", output_schemas=[S]), run=run,
                                   dialect=cd.DUCKDB))

    def call(tool, **args):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": tool, "arguments": args}})
        return json.loads(r.json()["result"]["content"][0]["text"])

    call.db = con
    return call


def rows(call, tbl):
    cur = call.db.execute(f"SELECT * FROM {tbl} ORDER BY patient_id")
    cols = [d[0] for d in cur.description]
    return {r[0]: dict(zip(cols, r, strict=True)) for r in cur.fetchall()}


def test_choices_are_asked_not_defaulted(call):
    spec = {**SPEC, "comparator_index": None, "outcome": {**SPEC["outcome"], "window_days": None}}
    out = call("preview_study_table", spec=spec)
    text = " ".join(out["problems"])
    assert not out["ok"] and "comparator_index is the user's choice" in text and "window_days" in text


def test_outcome_window_cannot_start_before_time_zero(call):
    spec = {**SPEC, "outcome": {**SPEC["outcome"], "window_days": [-30, 365]}}
    assert not call("preview_study_table", spec=spec)["ok"]


def test_preview_groups_and_code(call):
    out = call("preview_study_table", spec=SPEC)
    assert out["ok"] and out["confirmation_code"] == st.code(SPEC)
    assert out["groups"]["intervention"]["patients"] == 3 and out["groups"]["comparator"]["patients"] == 3
    assert any("2023-01-01" in c for c in out["choices_to_confirm"])
    assert out["covariate_columns"] == ["age_at_index", "sex", "region", "diabetes", "prior_events"]


def test_build_needs_the_code_and_an_allowed_schema(call):
    out = call("build_study_table", spec=SPEC, output_table=f"{S}.st", confirmation_code="nope")
    assert not out["ok"] and "not been confirmed" in out["error"]
    call.db.execute("CREATE SCHEMA workspace.prod")
    out = call("build_study_table", spec=SPEC, output_table="workspace.prod.st", confirmation_code=st.code(SPEC))
    assert not out["ok"] and "outside the schemas" in out["error"]


def test_built_table_has_time_zero_rules_right(call):
    out = call("build_study_table", spec=SPEC, output_table=f"{S}.st", confirmation_code=st.code(SPEC))
    assert out["ok"] and out["patients"] == 6 and out["verified"] == "0 extra, 0 missing"
    assert out["for_define_study"]["treatment"] == {"column": "study_group", "treated_value": "intervention"}
    r = rows(call, f"{S}.st")
    assert r["m1"]["study_group"] == "intervention" and str(r["m1"]["index_date"]) == "2023-03-01"
    assert str(r["c1"]["index_date"]) == "2023-01-01"
    assert r["m1"]["diabetes"] == 1 and r["m2"]["diabetes"] == 0   # m2 diagnosed after time zero
    assert r["m1"]["any_ed_12m"] == 1 and r["m3"]["any_ed_12m"] == 0
    assert r["c1"]["any_ed_12m"] == 1 and r["c2"]["any_ed_12m"] == 0 and r["c3"]["any_ed_12m"] == 0
    assert r["m1"]["prior_events"] == 1 and r["c3"]["prior_events"] == 1  # before time zero only
    assert r["m1"]["age_at_index"] == 63 and r["m1"]["region"] == "North"


def test_count_outcome(call):
    spec = {**SPEC, "outcome": {**SPEC["outcome"], "type": "count", "test_col": None, "test_value": None}}
    spec["outcome"] = {k: v for k, v in spec["outcome"].items() if v is not None}
    out = call("build_study_table", spec=spec, output_table=f"{S}.st2", confirmation_code=st.code(spec))
    assert out["ok"] and out["for_define_study"]["outcome"]["type"] == "continuous"
    assert rows(call, f"{S}.st2")["m1"]["any_ed_12m"] == 2   # ED + clinic, both in the window


def test_comparator_time_zero_from_a_table_excludes_those_without(call):
    call.db.execute(f"CREATE TABLE {S}.visits (pid VARCHAR, first_visit DATE)")
    call.db.execute(f"INSERT INTO {S}.visits VALUES ('c1','2023-01-01'),('c2','2023-02-01')")
    spec = {**SPEC, "comparator_index": {"table": f"{S}.visits", "patient_id": "pid", "date": "first_visit"}}
    out = call("preview_study_table", spec=spec)
    assert out["groups"]["comparator"]["patients"] == 2
    assert any("1 cohort patients have no time zero" in w for w in out["warnings"])


def test_the_study_tools_accept_the_built_table(call):
    out = call("build_study_table", spec=SPEC, output_table=f"{S}.st", confirmation_code=st.code(SPEC))
    f = out["for_define_study"]
    study = {"design": {"question": "q", "population": "p", "intervention": "i", "comparator": "c",
                        "outcome": "o", "follow_up": "12 months"},
             "cohort_table": f["cohort_table"], "patient_id": f["patient_id"],
             "treatment": f["treatment"], "outcome": f["outcome"],
             "covariates": f["covariate_columns"], "covariates_before_time_zero": True,
             "method": "matching", "caliper": 0.2}
    d = call("define_study", study=study)
    assert d["ok"] and d["sizes"]["intervention"] == 3 and d["sizes"]["comparator"] == 3


def test_condition_covariate_from_a_year_column(call):
    call.db.execute(f"CREATE TABLE {S}.dxy (pid VARCHAR, label VARCHAR, yr INTEGER)")
    call.db.execute(f"INSERT INTO {S}.dxy VALUES ('m1','diabetes',2021),('m2','diabetes',2023)")
    mapping = {**MAPPING, "conditions": {"table": f"{S}.dxy", "patient_id": "pid", "code": "label", "year": "yr"}}
    spec = {**SPEC, "mapping": mapping}
    out = call("build_study_table", spec=spec, output_table=f"{S}.st3", confirmation_code=st.code(spec))
    r = rows(call, f"{S}.st3")
    assert out["ok"] and r["m1"]["diabetes"] == 1 and r["m2"]["diabetes"] == 0  # same year: not counted


def test_no_cte_name_is_reused_inside_a_nested_cte():
    import re

    from app.cohort import DATABRICKS
    sql = st.preview_sql(SPEC, DATABRICKS)
    names = re.findall(r"(?:WITH|,)\s*(\w+) AS \(", sql)
    assert len(names) == len(set(names)), names


def test_a_year_column_mapped_as_a_date_gives_a_clear_error(call):
    call.db.execute(f"CREATE TABLE {S}.dxy2 (pid VARCHAR, label VARCHAR, yr INTEGER)")
    mapping = {**MAPPING, "conditions": {"table": f"{S}.dxy2", "patient_id": "pid", "code": "label", "date": "yr"}}
    out = call("preview_study_table", spec={**SPEC, "mapping": mapping})
    assert not out["ok"] and "map it as 'year'" in out["error"]


def test_comparator_index_with_both_forms_is_a_problem_not_a_crash(call):
    out = call("preview_study_table", spec={**SPEC, "comparator_index": {"fixed_date": "2022-01-01",
                                                                         "table": f"{S}.members"}})
    assert not out["ok"] and "not both" in out["problems"][0]
    spec = {**SPEC, "comparator_index": {"fixed_date": "2022-01-01", "table": None}}
    assert call("preview_study_table", spec=spec)["ok"]
