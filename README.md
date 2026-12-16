# Cohort Builder MCP

An MCP server that lets AI agents (Genie Code, Genie One, the AI Playground) build a
patient cohort on **any** dataset in Unity Catalog, with every definitional choice made by
the user. It only builds cohorts: the earlier study server (matching, outcome models) is on
the branch [`study-mcp`](../../tree/study-mcp).

## Tools

| Tool | What it does |
|---|---|
| `describe_tables` | Columns, types, row counts, and the labels actually stored (e.g. condition and lab test names). Read-only. |
| `check_mapping` | Checks where patients, the index date, conditions and measures are in the user's own columns; returns it in plain words for the user to confirm. Read-only. |
| `preview_cohort` | The definition in plain words, patients left after each criterion (and how many had no reading), and a confirmation code. Read-only. |
| `build_cohort` | Creates the cohort table, only with the code from a preview of that exact definition; verifies it (0 extra, 0 missing) and returns the SQL that rebuilds it. |

Nothing is configured per dataset: the **mapping** travels with each call, so the same server
works on any tables. The server writes and runs the SQL; the agent only passes the user's choices.

## Rules the server enforces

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

The skill that goes with it (workflow, guardrails, Singapore cut-offs) is `skills/cohort-builder`
in the private repo `cohort-builder-test`.
