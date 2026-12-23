"""End-to-end: the four tools over HTTP (JSON-RPC, as Genie calls them) on a small dataset in
DuckDB whose right answers are known. The SQL is the same the server sends to Databricks,
with DuckDB's date function."""

from __future__ import annotations

import json

import duckdb
import pytest
from fastapi.testclient import TestClient

from app import cohort as cd
from app.config import Settings
from app.main import create_app

S = "workspace.cohort"

# p1: diabetes, HbA1c 9 and 8 before index (mean 8.5)        -> in for > 8.0
# p2: diabetes, HbA1c 7 before index                           -> out (7.0)
# p3: diabetes, no HbA1c reading at all                        -> out: missing, never 0
# p4: diabetes, HbA1c 9.5 but AFTER the index date only        -> out (outside the window)
# p5: hypertension only, HbA1c 10                              -> out (no diabetes)
# p6: diabetes, HbA1c 9, aged 15 at index                      -> out on age
# p7: "Diabetes" with a capital D (a different stored label)   -> only if asked for exactly
SEED = f"""
ATTACH ':memory:' AS workspace; CREATE SCHEMA {S};
CREATE TABLE {S}.master_patient (patient_id VARCHAR, date_of_birth DATE, gender VARCHAR, region VARCHAR);
INSERT INTO {S}.master_patient VALUES
 ('p1','1960-01-01','F','North'),('p2','1970-01-01','M','North'),('p3','1965-01-01','F','South'),
 ('p4','1955-01-01','M','South'),('p5','1950-01-01','F','North'),('p6','2008-06-01','M','North'),
 ('p7','1962-01-01','F','East');
CREATE TABLE {S}.program_members (patient_id VARCHAR, enrollment_date DATE);
INSERT INTO {S}.program_members VALUES
 ('p1','2023-06-01'),('p2','2023-06-01'),('p3','2023-06-01'),('p4','2023-06-01'),
 ('p5','2023-06-01'),('p6','2023-06-01'),('p7','2023-06-01');
CREATE TABLE {S}.chronic_conditions (patient_id VARCHAR, condition_name VARCHAR, diagnosed DATE);
INSERT INTO {S}.chronic_conditions VALUES
 ('p1','diabetes','2020-01-01'),('p2','diabetes','2020-01-01'),('p3','diabetes','2020-01-01'),
 ('p4','diabetes','2020-01-01'),('p5','hypertension','2020-01-01'),('p6','diabetes','2022-01-01'),
 ('p7','Diabetes','2021-01-01'),('p1','hypertension','2021-01-01');
CREATE TABLE {S}.lab_results (patient_id VARCHAR, test_name VARCHAR, value DOUBLE, test_date DATE);
INSERT INTO {S}.lab_results VALUES
 ('p1','HbA1c',9.0,'2023-01-01'),('p1','HbA1c',8.0,'2023-03-01'),('p1','LDL',3.0,'2023-03-01'),
 ('p2','HbA1c',7.0,'2023-02-01'),('p4','HbA1c',9.5,'2023-09-01'),('p5','HbA1c',10.0,'2023-02-01'),
 ('p6','HbA1c',9.0,'2023-02-01'),('p7','HbA1c',9.9,'2023-02-01');
"""

MAPPING = {
    "patients": {"table": f"{S}.master_patient", "patient_id": "patient_id",
                 "birth_date": "date_of_birth", "sex": "gender", "attributes": ["region"]},
    "index": {"table": f"{S}.program_members", "patient_id": "patient_id", "date": "enrollment_date"},
    "conditions": {"table": f"{S}.chronic_conditions", "patient_id": "patient_id",
                   "code": "condition_name", "date": "diagnosed"},
    "measures": [{"name": "hba1c_value", "table": f"{S}.lab_results", "patient_id": "patient_id",
                  "value": "value", "date": "test_date", "test_col": "test_name",
                  "test_value": "HbA1c", "aggregation": "mean", "window_days": [-365, -1]}],
}
CRITERIA = [
    {"kind": "condition", "labels": ["diabetes"]},
    {"kind": "age", "min": 18},
    {"kind": "measure", "measure": "hba1c_value", "op": ">", "value": 8.0},
]


@pytest.fixture
def db():
    con = duckdb.connect()
    con.execute(SEED)
    return con


@pytest.fixture
def call(db):
    def run(sql):
        cur = db.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        return cols, (cur.fetchall() if cur.description else [])

    client = TestClient(create_app(Settings(log_format="text", output_schemas=[S]), run=run, dialect=cd.DUCKDB))

    def call(tool, **args):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": tool, "arguments": args}})
        assert r.status_code == 200, r.text
        result = r.json()["result"]
        assert not result["isError"], result
        return json.loads(result["content"][0]["text"])

    call.db = db
    return call


def test_lists_the_builder_then_study_tools(call):
    client = TestClient(create_app(Settings(log_format="text"), run=lambda s: ([], []),
                                   dialect=cd.DUCKDB))
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = [t["name"] for t in r.json()["result"]["tools"]]
    assert names == ["describe_tables", "check_mapping", "preview_cohort", "build_cohort",
                     "preview_study_table", "build_study_table",
                     "define_study", "check_balance", "estimate_effect"]


def test_describe_shows_stored_labels(call):
    out = call("describe_tables", tables=[f"{S}.chronic_conditions", f"{S}.nope"])
    cols = {c["name"]: c for c in out["tables"][0]["columns"]}
    assert set(cols["condition_name"]["values"]) == {"diabetes", "hypertension", "Diabetes"}
    assert out["tables"][1]["error"]


def test_check_mapping_ok_and_reports_wrong_column(call):
    assert call("check_mapping", mapping=MAPPING)["ok"]
    bad = json.loads(json.dumps(MAPPING))
    bad["measures"][0]["value"] = "result"
    out = call("check_mapping", mapping=bad)
    assert not out["ok"] and "no column result" in out["problems"][0]


def test_aggregation_has_no_default(call):
    bad = json.loads(json.dumps(MAPPING))
    del bad["measures"][0]["aggregation"]
    out = call("check_mapping", mapping=bad)
    assert not out["ok"] and "user's choice" in out["problems"][0]


def test_preview_attrition_and_missing_readings(call):
    out = call("preview_cohort", mapping=MAPPING, criteria=CRITERIA)
    counts = [s["patients"] for s in out["attrition"]]
    assert counts == [7, 5, 4, 1]          # all, diabetes, 18+, HbA1c > 8.0
    assert out["attrition"][3]["of_which_no_reading"] == 2   # p3 (none) and p4 (outside window)
    assert out["cohort_size"] == 1 and "fewer than 20" in out["warnings"][0]
    assert "invent" in out["warnings"][0]


def test_labels_are_exact_no_codes_invented(call):
    out = call("preview_cohort", mapping=MAPPING,
               criteria=[{"kind": "condition", "labels": ["E11.9"]}])
    assert not out["ok"] and "do not substitute codes" in out["problems"][0]
    out = call("preview_cohort", mapping=MAPPING,
               criteria=[{"kind": "condition", "labels": ["diabetes", "Diabetes"]}])
    assert out["cohort_size"] == 6


def test_cut_off_and_operator_are_required(call):
    crit = [{"kind": "measure", "measure": "hba1c_value", "value": 8.0}]
    out = call("preview_cohort", mapping=MAPPING, criteria=crit)
    assert not out["ok"] and "operator is the user's choice" in out["problems"][0]


def test_build_needs_the_preview_code(call):
    out = call("build_cohort", mapping=MAPPING, criteria=CRITERIA,
               output_table=f"{S}.my_cohort", confirmation_code="guess")
    assert not out["ok"] and "not been confirmed" in out["error"]
    code = call("preview_cohort", mapping=MAPPING, criteria=CRITERIA)["confirmation_code"]
    changed = [*CRITERIA[:2], dict(CRITERIA[2], value=7.0)]
    out = call("build_cohort", mapping=MAPPING, criteria=changed,
               output_table=f"{S}.my_cohort", confirmation_code=code)
    assert not out["ok"]   # a code only fits the definition the user saw


def test_build_verifies_and_returns_rerunnable_sql(call):
    crit = [{"kind": "condition", "labels": ["diabetes"]},
            {"kind": "measure", "measure": "hba1c_value", "op": ">=", "value": 7.0}]
    code = call("preview_cohort", mapping=MAPPING, criteria=crit)["confirmation_code"]
    out = call("build_cohort", mapping=MAPPING, criteria=crit,
               output_table=f"{S}.my_cohort", confirmation_code=code)
    assert out["ok"] and out["patients"] == 3          # p1, p2, p6
    assert out["verified"].startswith("0 patients")
    rows = call.db.execute(f"SELECT patient_id FROM {S}.my_cohort ORDER BY 1").fetchall()
    assert [r[0] for r in rows] == ["p1", "p2", "p6"]
    call.db.execute(f"DROP TABLE {S}.my_cohort")
    call.db.execute(out["sql"])   # the returned SQL alone rebuilds it
    assert call.db.execute(f"SELECT COUNT(*) FROM {S}.my_cohort").fetchone()[0] == 3


def test_build_refuses_to_overwrite_a_source(call):
    crit = [{"kind": "condition", "labels": ["diabetes"]}]
    code = call("preview_cohort", mapping=MAPPING, criteria=crit)["confirmation_code"]
    out = call("build_cohort", mapping=MAPPING, criteria=crit,
               output_table=f"{S}.lab_results", confirmation_code=code)
    assert not out["ok"] and "source" in out["error"]


def test_other_criteria_kinds(call):
    crit = [{"kind": "condition", "labels": ["diabetes"], "before_index": True},
            {"kind": "sex", "values": ["F"]},
            {"kind": "attribute", "column": "region", "op": "=", "value": "South"},
            {"kind": "age", "min": 18, "max": 64}]
    out = call("preview_cohort", mapping=MAPPING, criteria=crit)
    assert [s["patients"] for s in out["attrition"]] == [7, 5, 2, 1, 1]   # p3: F, South, 58


def test_latest_aggregation(call):
    m = json.loads(json.dumps(MAPPING))
    m["measures"][0]["aggregation"] = "latest"
    crit = [{"kind": "measure", "measure": "hba1c_value", "op": "=", "value": 8.0}]
    out = call("preview_cohort", mapping=m, criteria=crit)
    assert out["cohort_size"] == 1   # p1's latest in window is 8.0


def test_unsafe_names_rejected(call):
    bad = json.loads(json.dumps(MAPPING))
    bad["conditions"]["code"] = "x; DROP TABLE y"
    out = call("check_mapping", mapping=bad)
    assert not out["ok"]
    out = call("preview_cohort", mapping=MAPPING,
               criteria=[{"kind": "condition", "labels": ["o'brien\\"]}])
    assert not out["ok"]   # quoted safely: simply not found


def test_databricks_sql_shape():
    sql = cd.build_sql(MAPPING, CRITERIA, f"{S}.c", cd.DATABRICKS)
    assert "datediff(r.test_date, x.enrollment_date) BETWEEN -365 AND -1" in sql
    assert "COALESCE" in sql and "E11" not in sql
    assert cd.DATABRICKS.text("a\\'b") == "'a\\\\''b'"


def test_preview_lists_choices_to_confirm(call):
    out = call("preview_cohort", mapping=MAPPING, criteria=CRITERIA)
    assert "hba1c_value: readings combined by mean, over days -365 to -1 from the index date" in out["choices_to_confirm"]
    assert "cut-off: hba1c_value > 8.0" in out["choices_to_confirm"]
    assert "asked, not assumed" in out["next"]


def test_build_grants_read_to_the_caller():
    seen = []
    con = duckdb.connect()
    con.execute(SEED)

    def run(sql):
        if sql.startswith("GRANT"):
            seen.append(sql)
            return [], []
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        return cols, (cur.fetchall() if cur.description else [])

    client = TestClient(create_app(Settings(log_format="text", output_schemas=[S]), run=run, dialect=cd.DUCKDB))

    def call(tool, **args):
        r = client.post("/mcp", headers={"X-Forwarded-Email": "analyst@example.com"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": tool, "arguments": args}})
        return json.loads(r.json()["result"]["content"][0]["text"])

    crit = [{"kind": "condition", "labels": ["diabetes"]}]
    code = call("preview_cohort", mapping=MAPPING, criteria=crit)["confirmation_code"]
    out = call("build_cohort", mapping=MAPPING, criteria=crit, output_table=f"{S}.c2", confirmation_code=code)
    assert seen == [f"GRANT SELECT ON TABLE {S}.c2 TO `analyst@example.com`"]
    assert out["readable_by"] == "analyst@example.com"


def test_grant_refuses_odd_addresses():
    assert cd.grant_read_sql(f"{S}.c", "x`; DROP TABLE y; --@a.com") is None
    assert cd.grant_read_sql(f"{S}.c", "") is None


def test_instructions_forbid_doing_it_yourself_when_a_tool_fails():
    from app.mcp_server import INSTRUCTIONS
    assert "Never build or check the cohort with your own SQL" in INSTRUCTIONS


def test_exclusion_keeps_only_patients_without_the_condition(call):
    # p1 also has hypertension: excluding it leaves the other adults with diabetes over 8.0
    crit = [{"kind": "condition", "labels": ["diabetes"]},
            {"kind": "condition", "labels": ["hypertension"], "exclude": True}]
    out = call("preview_cohort", mapping=MAPPING, criteria=crit)
    assert out["definition"][1] == "does NOT have 'hypertension'"
    assert any(c.startswith("exclusion:") for c in out["choices_to_confirm"])
    with_dx = out["attrition"][1]["patients"]
    assert out["attrition"][2]["patients"] == with_dx - 1


def test_exclusion_of_a_label_nobody_has_is_a_warning(call):
    crit = [{"kind": "condition", "labels": ["diabetes"]},
            {"kind": "condition", "labels": ["cancer"], "exclude": True}]
    out = call("preview_cohort", mapping=MAPPING, criteria=crit)
    assert out["ok"] and any("cancer" in w for w in out["warnings"])


def test_only_conditions_can_be_exclusions(call):
    crit = [{"kind": "measure", "measure": "hba1c_value", "op": ">", "value": 8.0, "exclude": True}]
    out = call("preview_cohort", mapping=MAPPING, criteria=crit)
    assert not out["ok"] and "only condition" in " ".join(out["problems"])


def test_build_refuses_a_schema_outside_the_allowed_ones(call):
    call.db.execute("CREATE SCHEMA workspace.prod")
    code = call("preview_cohort", mapping=MAPPING, criteria=CRITERIA)["confirmation_code"]
    out = call("build_cohort", mapping=MAPPING, criteria=CRITERIA,
               output_table="workspace.prod.cohort", confirmation_code=code)
    assert not out["ok"] and "outside the schemas" in out["error"]
    assert not call.db.execute("SELECT * FROM information_schema.tables WHERE table_schema = 'prod'").fetchall()
