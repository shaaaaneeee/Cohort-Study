# Cohort Builder MCP

An MCP server that lets AI agents (Genie Code, Genie One, the AI Playground) build a
patient cohort on **any** dataset in Unity Catalog, then run a cohort study on it, with every
choice made by the user. The study tools follow the workflow and guardrails of the
[rwe-cohortstudy](https://github.com/databricks-solutions/vital-skills) skill and were written
fresh; the earlier study server is kept on the branch [`study-mcp`](../../tree/study-mcp).

## Tools

| Tool | What it does |
|---|---|
| `describe_tables` | Columns, types, row counts, and the labels actually stored (e.g. condition and lab test names). Read-only. |
| `check_mapping` | Checks where patients, the index date, conditions and measures are in the user's own columns; returns it in plain words for the user to confirm. Read-only. |
| `preview_cohort` | The definition in plain words, patients left after each criterion (and how many had no reading), and a confirmation code. Read-only. |
| `build_cohort` | Creates the cohort table, only with the code from a preview of that exact definition; verifies it (0 extra, 0 missing) and returns the SQL that rebuilds it. |

| `preview_study_table` | From a built cohort, the one-row-per-patient study table: study_group, index_date (time zero), baseline covariates (only before time zero), outcome (only after it). Groups, descriptive outcome rate, choices to confirm, a code. Read-only. |
| `build_study_table` | Creates it, only with that code; verifies it (0 extra, 0 missing) and returns what `define_study` needs. |
| `define_study` | The study (PICO, intervention/comparator column and value, outcome, baseline covariates, caliper) checked against the cohort table; plain-words summary, choices to confirm, group sizes, confirmation code. Read-only. |
| `check_balance` | Propensity score (logistic, AUC), common support (outside it: counted and trimmed), then the user's method: 1:1 nearest-neighbour matching on logit(PS) with a caliper, or inverse probability weighting (stabilized ATE or ATT) with effective sample sizes; SMD before/after, Table 1. Read-only. |
| `estimate_effect` | Only if every SMD < 0.1: binary outcome → OR, RR, RD; continuous → mean difference; each with 95% CI (HC1 robust SE) and an E-value. |

### rwe-cohortstudy guardrails, in code

| Guardrail | Enforced by |
|---|---|
| 1 Baseline confounders only | `define_study` refuses until the user confirms every covariate was measured before time zero |
| 2 Common support | patients outside it are reported and trimmed before matching |
| 3 No effect before balance | `estimate_effect` re-runs the matching and refuses while any SMD ≥ 0.1 |
| 4 No unadjusted causal claim | crude rates are returned labelled "descriptive only" |
| 5 95% CI, robust SE | every estimate; HC1 standard errors |
| 6 Sensitivity analysis | an E-value comes with every effect |
| 7 PH test before Cox | time-to-event is refused until a Cox model with a Schoenfeld test is added |

Nothing is configured per dataset: the **mapping** and the **study** travels with each call, so the same server
works on any tables. The server writes and runs the SQL; the agent only passes the user's choices.

## Rules the server enforces

- Tables are only created in the schemas in `OUTPUT_SCHEMAS` (`app.yaml`; on Healix, the sandbox schema only). Anything else is refused.
- `"exclude": true` on a condition criterion keeps only patients without it (e.g. prior cancer before the index date).
- The study table's comparator time zero, outcome window and look-back have no defaults: the user chooses them.

- No defaults for definitional choices: every cut-off, operator, aggregation (mean, max, min,
  latest, count) and time window must be given.
- Condition labels match exactly as stored. A label the data doesn't contain is reported, never
  translated into an invented code.
- A patient with no reading fails that criterion; previews report how many had no reading.
- Too small (fewer than 20): the preview tells the agent to let the user choose, never to
  loosen or swap criteria itself.
- Building needs the confirmation code from a preview of that exact definition, and can't
  overwrite a source table.

## Example

```json
{"mapping": {
   "patients":   {"table": "workspace.cohort.master_patient", "patient_id": "patient_id",
                  "birth_date": "date_of_birth", "sex": "gender"},
   "index":      {"table": "workspace.cohort.program_members", "patient_id": "patient_id",
                  "date": "enrollment_date"},
   "conditions": {"table": "workspace.cohort.chronic_conditions", "patient_id": "patient_id",
                  "code": "condition_name"},
   "measures":   [{"name": "hba1c_value", "table": "workspace.cohort.lab_results",
                   "patient_id": "patient_id", "value": "value", "date": "test_date",
                   "test_col": "test_name", "test_value": "HbA1c",
                   "aggregation": "mean", "window_days": [-365, -1]}]},
 "criteria": [{"kind": "condition", "labels": ["diabetes"]},
              {"kind": "age", "min": 18},
              {"kind": "measure", "measure": "hba1c_value", "op": ">", "value": 8.0}]}
```

## Run and test

```bash
cd server
pip install -r requirements-dev.txt
python -m pytest -q          # end-to-end on a small DuckDB dataset with known answers
ruff check .
```

## Deploy as a Databricks App

1. Create an app with source folder `server/`, and add a SQL warehouse resource with key `sql-warehouse`.
2. Grant the app's service principal `SELECT` on the source tables and `CREATE TABLE` on the
   schema where cohorts go.
3. Set `CORS_ORIGINS` in `app.yaml` to the workspace URL, deploy, and add `<app-url>/mcp` as an
   MCP connector in Genie.

The skill that goes with it (workflow, guardrails, Singapore cut-offs) is
`skills/cohort-definition` in the repo `cohort-builder-test`.
