"""The study tools over HTTP (JSON-RPC, as Genie calls them), on synthetic cohorts in DuckDB.

Two datasets with different table and column names: nothing about the data is in the server.
"""

from __future__ import annotations

import json

import duckdb
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import cohort as cd
from app import study as sd
from app.config import Settings
from app.main import create_app

S = "workspace.cohort"


def synthetic(n: int, seed: int, true_log_rr: float, separation: float = 0.04) -> pd.DataFrame:
    """Older patients are more likely to be treated and to have the outcome (confounding)."""
    rng = np.random.default_rng(seed)
    age = rng.normal(60, 10, n).round(0)
    sex = rng.choice(["F", "M"], n)
    smoker = rng.integers(0, 2, n)
    p_t = 1 / (1 + np.exp(-(separation * (age - 60) + 0.3 * smoker)))
    t = rng.random(n) < p_t
    p_y = np.clip(0.15 * np.exp(0.02 * (age - 60) + 0.3 * smoker + true_log_rr * t), 0, 0.95)
    y = (rng.random(n) < p_y).astype(int)
    return pd.DataFrame({"id": [f"p{i:04d}" for i in range(n)], "age": age, "sex": sex,
                         "smoker": smoker, "t": t, "y": y})


def make_db(tables: dict[str, pd.DataFrame]) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"ATTACH ':memory:' AS workspace; CREATE SCHEMA {S};")
    for name, df in tables.items():
        con.register("src", df)
        con.execute(f"CREATE TABLE {S}.{name} AS SELECT * FROM src")
        con.unregister("src")
    return con


@pytest.fixture(scope="module")
def client():
    a = synthetic(1200, 1, true_log_rr=-0.7).rename(columns={
        "id": "patient_id", "t": "enrolled", "y": "ed_visit"})
    a["enrolled"] = np.where(a["enrolled"], "Programme A", "Usual care")
    b = synthetic(1000, 2, true_log_rr=0.0).rename(columns={
        "id": "person_key", "age": "age_years", "sex": "gender", "smoker": "smokes",
        "t": "drug_a", "y": "readmitted"})
    b["drug_a"] = b["drug_a"].astype(int)
    c = synthetic(400, 3, true_log_rr=0.0, separation=0.6)  # groups barely overlap on age
    con = make_db({"programme_cohort": a, "other_cohort": b, "separated_cohort": c})

    def run(sql: str):
        cur = con.execute(sql)
        return [d[0] for d in cur.description or []], cur.fetchall()

    app = create_app(Settings(databricks_warehouse_id="x", output_schemas=[S]), run=run, dialect=cd.DUCKDB)
    with TestClient(app) as tc:
        yield tc


def call(client, tool: str, **args):
    r = client.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": tool, "arguments": args}})
    assert r.status_code == 200, r.text
    return json.loads(r.json()["result"]["content"][0]["text"])


DESIGN = {"question": "Does Programme A reduce ED visits?", "population": "Adults in the cohort",
          "intervention": "Programme A", "comparator": "Usual care",
          "outcome": "Any ED visit in follow-up", "follow_up": "12 months from enrolment"}

STUDY_A = {"design": DESIGN, "cohort_table": f"{S}.programme_cohort", "patient_id": "patient_id",
           "treatment": {"column": "enrolled", "treated_value": "Programme A"},
           "outcome": {"column": "ed_visit", "type": "binary"},
           "covariates": ["age", "sex", "smoker"], "covariates_before_time_zero": True,
           "method": "matching", "caliper": 0.2}

STUDY_B = {"design": {**DESIGN, "question": "Does drug A change readmission?",
                      "intervention": "Drug A", "comparator": "No drug A"},
           "cohort_table": f"{S}.other_cohort", "patient_id": "person_key",
           "treatment": {"column": "drug_a", "treated_value": 1},
           "outcome": {"column": "readmitted", "type": "binary"},
           "covariates": ["age_years", "gender", "smokes"], "covariates_before_time_zero": True,
           "method": "matching", "caliper": 0.2}


def tools(client) -> set[str]:
    r = client.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    return {t["name"] for t in r.json()["result"]["tools"]}


def test_study_tools_are_listed(client):
    assert {"define_study", "check_balance", "estimate_effect"} <= tools(client)


def test_define_study_asks_instead_of_assuming(client):
    s = {**STUDY_A, "covariates_before_time_zero": False}
    s.pop("caliper")
    s["design"] = {**DESIGN, "follow_up": ""}
    out = call(client, "define_study", study=s)
    assert not out["ok"]
    text = " ".join(out["problems"])
    assert "follow_up" in text and "before time zero" in text and "caliper" in text


def test_time_to_event_refused_until_cox_with_ph_test(client):
    out = call(client, "define_study", study={**STUDY_A, "outcome": {"column": "ed_visit",
                                                                       "type": "time_to_event"}})
    assert not out["ok"] and "proportional-hazards" in out["problems"][0]


def test_unknown_column_is_reported(client):
    out = call(client, "define_study", study={**STUDY_A, "covariates": ["age", "bmi"]})
    assert not out["ok"] and "bmi" in out["problems"][0]


def test_define_returns_summary_choices_and_code(client):
    out = call(client, "define_study", study=STUDY_A)
    assert out["ok"]
    assert out["confirmation_code"] == sd.code(STUDY_A)
    assert out["sizes"]["analysed"] == 1200
    assert any("caliper 0.2" in c for c in out["choices_to_confirm"])


def test_steps_need_the_confirmation_code(client):
    for tool in ("check_balance", "estimate_effect"):
        out = call(client, tool, study=STUDY_A, confirmation_code="nope")
        assert not out["ok"] and "not been confirmed" in out["error"]


def test_balance_then_effect_programme(client):
    code = sd.code(STUDY_A)
    bal = call(client, "check_balance", study=STUDY_A, confirmation_code=code)
    assert bal["ok"] and bal["balanced"], bal["unbalanced_covariates"]
    assert all(abs(r["smd_after"]) < 0.1 for r in bal["balance"])
    assert any(abs(r["smd_before"]) >= 0.1 for r in bal["balance"])  # there was confounding
    assert "not a treatment effect" in bal["descriptive_only_unadjusted"]["note"]
    eff = call(client, "estimate_effect", study=STUDY_A, confirmation_code=code)
    assert eff["ok"]
    rr = eff["effect"]["risk_ratio"]
    assert rr["ci95"][0] < rr["estimate"] < rr["ci95"][1]
    assert rr["ci95"][1] < 1  # the programme lowers the risk (true RR exp(-0.7) = 0.50)
    assert eff["effect"]["sensitivity"]["evalue_point"] > 1
    again = call(client, "estimate_effect", study=STUDY_A, confirmation_code=code)
    assert again["effect"] == eff["effect"]  # deterministic


def test_other_dataset_other_names_no_effect(client):
    code = call(client, "define_study", study=STUDY_B)["confirmation_code"]
    eff = call(client, "estimate_effect", study=STUDY_B, confirmation_code=code)
    assert eff["ok"]
    lo, hi = eff["effect"]["risk_ratio"]["ci95"]
    assert lo < 1 < hi  # true RR is 1
    assert eff["effect"]["sensitivity"]["evalue_ci"] == 1.0


def test_no_effect_without_balance(client):
    s = {**STUDY_A, "cohort_table": f"{S}.separated_cohort", "patient_id": "id",
         "treatment": {"column": "t", "treated_value": True},
         "outcome": {"column": "y", "type": "binary"}, "caliper": 1.0}
    code = call(client, "define_study", study=s)["confirmation_code"]
    bal = call(client, "check_balance", study=s, confirmation_code=code)
    assert bal["ok"] and not bal["balanced"] and "age" in bal["unbalanced_covariates"]
    assert bal["propensity_model"]["outside_common_support"] > 0
    eff = call(client, "estimate_effect", study=s, confirmation_code=code)
    assert not eff["ok"] and "guardrail 3" in eff["error"]
    assert "effect" not in eff


def test_evalue_matches_the_skill():
    e = sd.evalue(0.72, 0.55, 0.94)
    assert e["evalue_point"] == pytest.approx(2.13, abs=0.01)
    assert e["evalue_ci"] == pytest.approx(1.32, abs=0.01)


def test_decimal_numbers_from_the_warehouse_stay_numeric():
    from decimal import Decimal
    df = pd.DataFrame({"age": [Decimal("60"), Decimal("71"), Decimal("55")], "sex": ["F", "M", "F"],
                       "flag": [True, False, True]})
    x = sd.design_matrix(df, ["age", "sex", "flag"])
    assert list(x.columns) == ["age", "sex=F", "sex=M", "flag"]
    assert x["age"].tolist() == [60.0, 71.0, 55.0]


def test_method_is_the_users_choice(client):
    s = {k: v for k, v in STUDY_A.items() if k not in ("method", "caliper")}
    out = call(client, "define_study", study=s)
    assert not out["ok"] and "method is the user's choice" in " ".join(out["problems"])
    out = call(client, "define_study", study={**s, "method": "ipw"})
    assert not out["ok"] and "estimand is the user's choice" in " ".join(out["problems"])


@pytest.mark.parametrize("estimand", ["ATE", "ATT"])
def test_ipw_balances_and_recovers_the_effect(client, estimand):
    s = {k: v for k, v in STUDY_A.items() if k != "caliper"} | {"method": "ipw", "estimand": estimand}
    code = call(client, "define_study", study=s)["confirmation_code"]
    bal = call(client, "check_balance", study=s, confirmation_code=code)
    assert bal["ok"] and bal["balanced"], bal["balance"]
    st = bal["stages"][-1]
    assert st["stage"] == f"Weighted (IPW, {estimand})" and st["effective_sample_size"]["intervention"] > 100
    eff = call(client, "estimate_effect", study=s, confirmation_code=code)
    lo, hi = eff["effect"]["risk_ratio"]["ci95"]
    assert hi < 1 and lo < 0.5 < hi  # true RR 0.50
    assert eff["effect"]["sensitivity"]["evalue_point"] > 1

