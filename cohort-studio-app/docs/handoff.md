# Handoff: Cohort Studio

Last updated: 8 December 2026. Read this first if you are picking the project
up. It says what exists, where it stands, why it is built this way, and what
is left. The other docs go into detail:

- How the server works: [`../README.md`](../README.md)
- Deploying, connecting agents, moving to Healix: [`databricks-app.md`](databricks-app.md)
- How Genie One uses the tools: [`genie-evaluation.md`](genie-evaluation.md)

## 1. What this is

Cohort Studio answers questions like *"Does Programme A reduce ED
attendances?"* with an observational cohort study: it matches each programme
member to a similar non-member (propensity scores), then fits the outcome model
the outcome type calls for (Poisson, logistic, Cox, or a repeated-measures
model). It runs as an **MCP server** on Databricks, so an AI agent (Genie One,
Genie Code, the AI Playground) holds the conversation while every number comes
from this server's tested code. The agent never writes SQL and never sees
patient-level rows.

All data in this repo is synthetic, with a planted programme effect (rate
ratio 0.70) and a planted selection bias the analysis has to remove.

## 2. Status at a glance

| Area | Status |
| --- | --- |
| MCP server (5 tools) | Done, deployed and tested on a Databricks test workspace |
| Clarification layer: open questions, summary, confirmation code | Done |
| Genie Code and AI Playground connection | Done |
| Genie One connection (through Unity Gateway) | Done; 10-question evaluation in [`genie-evaluation.md`](genie-evaluation.md) |
| Move to Healix | **Waiting** on access. The backend has been copied into the Healix repository; every line to change is marked `HEALIX` |
| Lab-value criteria (e.g. "uncontrolled HbA1c") | **Not started.** The data has no lab table yet; see section 7 |
| Automated tests on `main` | **Not on `main`.** The test suite is on `archive/mcp-with-postgres-tests` |

## 3. How it got here

| When | What happened | Why |
| --- | --- | --- |
| Oct 2026 | Reviewed the original prototype; rebuilt it as a web app (React frontend, FastAPI backend, PostgreSQL) on a cloud platform | Separate the AI from the analysis, with read-only database access |
| Nov 2026 | Compared the platform's own AI coding assistant with the tool on the same questions | Given only a study design it reached a different estimate and never asked a question; given the method rules it matched exactly. Conclusion: the value is in the fixed method and the clarification, not the chat |
| Nov 2026 | Turned the backend's tools into an MCP server and ran it in the AI Playground, then Genie Code, then Genie One | Lets the platform's own agents use the tested method instead of writing their own SQL |
| Nov 2026 | Added the clarification layer (`review_study`, `check_study` with a confirmation code, `run_study` that needs the code) | Stop the agent assuming details the user never chose |
| Nov 2026 | Trimmed `main` to what runs on Databricks; removed the `mcp` package (blocked) and wrote a small MCP layer (`app/mcp_protocol.py`) | Prepare for Healix, which has stricter package rules |
| Dec 2026 | Reviewed Databricks' open-source cohort-builder agent skill and adapted it to Singapore guidelines | See section 6 |

Earlier versions are kept on branches, not deleted:
`archive/web-app-and-assistant` (the web app and its study assistant) and
`archive/mcp-with-postgres-tests` (PostgreSQL support and the test suite).

## 4. Key design decisions

- **The agent asks, the server decides.** Open choices (outcome, follow-up,
  covariates, population) come back from `review_study` as questions with
  options. `run_study` refuses to run without the confirmation code from
  `check_study`, so the order is enforced in code, not only in the prompt.
- **No unmatched comparisons.** A raw members-vs-non-members comparison mostly
  shows who enrols (sicker patients), not what the programme does. The tools
  refuse it and offer the matched study instead.
- **One config file per dataset.** `backend/config/mapping.yaml` names every
  table and column, so moving to new data means editing the mapping, not the
  code.
- **Values are checked against the data.** `list_values` returns the exact
  spellings of filter values before filtering (e.g. `M` vs `Male`).
- **No secrets in the app.** Databricks signs in every caller; the app reads
  the tables as its own service principal.

## 5. Running it

Follow [`databricks-app.md`](databricks-app.md): load the synthetic data, deploy
`backend/` as a Databricks App, connect an agent. About 30 minutes. Reference
result on the synthetic data (ED attendance count, 12 months, matched on age,
gender and prior ED use): **rate ratio 0.97 (95% CI 0.65–1.46), p = 0.90**.

Before merging any change:

```sh
cd backend
pip install -r requirements.txt ruff mypy pandas-stubs types-PyYAML scipy-stubs
ruff check . && ruff format --check . && mypy
```

## 6. Related work: the cohort-builder skill review

Databricks publishes an open-source agent skill (`vital-skills`,
`cohort-builder`) that builds patient cohorts from coded clinical data. It was
reviewed and tested in December 2026 in a separate private repo
(`cohort-builder-test`), which holds a trimmed copy, the test data and the
findings.

What matters for this project:

- **Same core idea as ours:** the agent calls vetted code and asks the user
  before choosing anything ambiguous.
- **What it has that we don't:** a **clinical threshold registry** that turns
  vague terms ("uncontrolled HbA1c", "obese") into cut-offs the user picks
  from, and a **post-build check** that no patient was wrongly included or
  left out.
- **Adapted to Singapore:** its thresholds were changed to Singapore guidelines
  (ACE clinical guidance, HPB-MOH obesity guidelines): Asian BMI cut-offs
  (23 / 27.5), an HbA1c option at the ACE target of 7.0%, and LDL in mmol/L.
  Each change is commented in its `criteria.py` with what it used to be.
- **Where each fits:** on Healix, code execution is enabled for **Genie Code
  only**. In Genie One the skill cannot run its scripts, and in testing it
  followed the skill only loosely (it missed the Singapore option and
  mislabelled a count). Our MCP's tools run on our own server, so Genie One
  gets enforced logic without code execution. Recommendation: **our MCP for
  policy users in Genie One, the skill for analysts in Genie Code.**

## 7. Known issues and limitations

- **The agent can still skip the tools.** The server instructions and tool
  descriptions steer Genie One to the tools, but it is not guaranteed; see
  question 9 in [`genie-evaluation.md`](genie-evaluation.md) (defaults stated
  after running rather than before).
- **No lab data.** The synthetic data has patients, chronic conditions, ED
  attendances and programme membership only, so lab-value criteria cannot be
  expressed yet. Adding them needs a lab table in the data and the mapping
  first.
- **Synthetic data only.** Real data will need the column names, coverage
  dates and diagnosis coding confirmed (ICD-9, ICD-10 or free text).
- **Credentials expire.** The Genie One connection signs in with a service
  principal secret; generate a new one before it expires
  ([`databricks-app.md`](databricks-app.md), section 2).
- **Idle apps stop** on the Free Edition test workspace: start the app before
  a demo.
- **No tests on `main`** (see section 2).
- **Old feature branches.** Branches such as `feat/*`, `fix/*`, `docs/*` and
  `chore/*` are already merged and can be deleted once nobody needs them.

## 8. Suggested next steps

To be agreed with the supervisor; listed in a sensible order.

1. **Healix:** when access is granted, deploy following
   [`databricks-app.md`](databricks-app.md) section 4, rerun the reference
   study and the Genie One evaluation questions, and record the differences.
2. **Real-data mapping:** confirm the tables and columns for each role in
   `mapping.yaml`, how diagnoses are coded, and how values such as sex are
   spelled.
3. **Lab criteria:** if Healix has lab results, add a lab source to the
   mapping and a Singapore threshold registry like the skill's, with
   `review_study` asking the user which cut-off to use.
4. **Post-build check:** after building the cohort, confirm every member meets
   the criteria and no eligible patient was left out.
5. **Tests:** bring the test suite back from `archive/mcp-with-postgres-tests`
   for the Databricks query path.

## 9. Open questions

- What should vague clinical terms (e.g. "uncontrolled HbA1c") mean at MOH,
  and who decides? Singapore guidelines give an HbA1c *target* (7.0% or
  below), not an "uncontrolled" cut-off.
- Which diagnosis coding systems does the Healix data use?
- Does Healix have a lab results table, and in which units?
- Which copy is the source of truth once on Healix: the Healix repository or
  this repo's `main`?
