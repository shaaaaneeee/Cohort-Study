# Handoff: Cohort Studio

Last updated: 8 December 2026 (server and skill split). Read this first if you are picking the project
up. It says what exists, where it stands, why it is built this way, and what
is left. The other docs go into detail:

- How the server works: [`../README.md`](../README.md)
- Who is in a study, and the Singapore cut-offs: `skills/cohort-definition/SKILL.md` in the repo `cohort-builder-test`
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
| Cohort-definition skill (who is in the study, Singapore cut-offs) | Done and tested in Genie Code (8 Dec 2026): asks for every cut-off, re-asks skipped questions, runs only on an explicit yes. Instructions only, so it also works in Genie One; see the README, *The server and the skill* |
| Lab results in the data (HbA1c, BP, LDL, BMI, eGFR) | Done in the synthetic data and the mapping; the server checks lab criteria |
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
| Dec 2026 | Added a synthetic lab table and lab-criteria checks to the server, and moved everything about who is in the study (population questions, Singapore cut-offs) into a cohort-definition skill | Keep the server small: the skill holds the know-how, the server the data, checks and analysis. The version with the cut-offs inside the server is on `archive/mcp-with-lab-thresholds` |

Earlier versions are kept on branches, not deleted:
`archive/web-app-and-assistant` (the web app and its study assistant) and
`archive/mcp-with-postgres-tests` (PostgreSQL support and the test suite).

## 4. Key design decisions

- **The agent asks, the server decides.** Open study-design choices
  (outcome, follow-up, covariates) come back from `review_study` as questions
  with options; who is in the study is asked through the cohort-definition
  skill. `run_study` refuses to run without the confirmation code from
  `check_study`, so the order is enforced in code, not only in the prompt.
- **No unmatched comparisons.** A raw members-vs-non-members comparison mostly
  shows who enrols (sicker patients), not what the programme does. The tools
  refuse it and offer the matched study instead.
- **Server for the work, skill for the know-how.** The skill (instructions
  only) tells the agent how to define the cohort and which Singapore cut-offs
  to offer; editing a cut-off is editing a markdown file, with no redeploy.
  The server keeps the guardrails that must hold whatever the agent does: a
  criterion needs a cut-off, a lab criterion names one test, values must
  exist, and a patient with no reading fails a lab criterion rather than
  counting as 0.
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
reviewed and tested in December 2026 in a separate repo
(`cohort-builder-test`), which holds a trimmed copy, the test data and the
findings. That repo is also where our own **cohort-definition** skill lives
(`skills/cohort-definition`), next to the Databricks one.

What matters for this project:

- **Same core idea as ours:** the agent calls vetted code and asks the user
  before choosing anything ambiguous.
- **What it had that we didn't:** a **clinical threshold registry** (now in our cohort-definition skill, December 2026) that turns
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
  policy users in Genie One, the skill for analysts in Genie Code.** Our own
  cohort-definition skill follows from this: it has no scripts, only
  instructions that call our MCP tools, so it works in Genie One too.

## 7. Known issues and limitations

- **The agent can still skip the tools.** The server instructions and tool
  descriptions steer Genie One to the tools, but it is not guaranteed; see
  question 9 in [`genie-evaluation.md`](genie-evaluation.md) (defaults stated
  after running rather than before).
- **Lab criteria use the mean of the last 12 months.** A patient with no
  reading in that window is left out. Clinicians often use the most recent
  reading instead; that would need a new "latest value" aggregation.
- **Lab test names and units must match.** Real data must spell each test as
  one of the names in the skill's `references/singapore-thresholds.md` and
  store it in the listed unit (LDL in mmol/L), or the cut-offs will be wrong.
- **A skill guides, it does not force.** The agent may skip or bend the
  skill's steps; the server's checks catch a missing cut-off or an unknown
  value, but not a cut-off the agent chose without asking.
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

### Issues we faced when testing (Genie Code + skill, Dec 2026)

- **"Failed to fetch" (fixed).** Genie Code calls the app from the browser,
  and the CORS check rejected its extra headers (`OPTIONS /mcp` → 400
  "Disallowed CORS headers"). Fixed by allowing any request header; origins
  are still limited to the workspace (`app/main.py`). After a fix, pull the
  Git folder before redeploying, or the app keeps the old code.
- **Stale skill copy (fixed).** Genie loaded an old copy of the skill (five
  rules instead of eight), so it picked its own cut-off. Load the skill from
  the `cohort-builder-test` Git folder, not a copied or uploaded one, and pull
  after every change. Quick check: ask Genie to quote rule 8.
- **Skipped questions taken as consent (fixed in the skill).** With the old
  skill, skipping a question made Genie choose "defaults" and run. Rules 1
  and 8 now say a skipped answer is not a choice and `run_study` needs an
  explicit yes. Retested: it asks again, does not widen a too-small cohort on
  its own, and waits for "yes". Limit: the confirmation code only proves
  `check_study` ran; the skill, not the server, enforces the user's yes.
- **Different choices, different answers.** Two runs of the same question
  gave OR 0.96 (any ED visit, age and gender) and RR 2.37 (ED visit count,
  plus prior ED visits). Same design gives the same result, so the server is
  reproducible; the choices are what change the answer.
- **Genie One (15 Dec 2026, passed).** Same guardrail tests as Genie Code:
  it quoted rules 1 and 8, asked again after "skip", refused "just pick for
  me", waited at a too-small cohort and ran only on "yes" (RR 2.37, the same
  as Genie Code). Genie One asks in plain text and waits: its questions do
  **not** time out, unlike Genie Code's question cards.
- **Missing lab values (fixed, verified).** eGFR < 60 gave 19 treated and
  eGFR ≥ 60 gave 82; the 34 with no reading were in neither group, so a
  missing value now fails the criterion instead of counting as 0.
- **Agent widened a cohort on its own (fixed).** With eGFR < 60 too small,
  Genie One checked eGFR < 90 by itself, a cut-off not in the reference
  list. Cause: the server's too-small message said "Widen the cohort", and a
  fully specified question made Genie skip loading the skill. Fix: the
  message and the server instructions now say to ask the user and never
  change, check or invent a cut-off; skill rule 8 says the same. Retested:
  it listed only reference options, remove, or stop, and waited.
- **Skill only vs MCP + skill (15 Dec 2026, Genie Code).** With only the
  Databricks cohort-builder skill on and our MCP tools denied, Genie Code did
  not load the skill, asked nothing, picked "latest HbA1c ≥ 7.0%" itself and
  ran two analyses of its own SQL (RR 2.14, 95% CI 0.90–5.09; and a +0.02
  visits difference). With our MCP + skill it asks every choice and gives one
  tested result (RR 2.37 for the confirmed design). A skill alone does not
  make the method consistent.
- **Platform tool approval exists (to explore).** Genie Code's connector
  settings offer, per tool: Always allow, Auto approve, Ask first, Deny. Our
  tools are on "Ask first", yet tests ran without approval prompts, so the
  chat's own auto-approve mode may override it. Worth checking whether
  run_study can require a person's approval: that would close the consent gap.
- **Intermittent "Failed to generate OAuth token" (open).** Sometimes
  Genie Code cannot get a sign-in token for the app; the call never reaches
  the server (no `POST /mcp` in the logs). Refreshing the page fixes it.
  Not fixable in our code; recheck on Healix and raise with Databricks if it
  persists.
- **Security scan "12 critical" (false positive).** The Apps scanner flags
  SQL built with f-strings in `app/db/queries.py` and one error message in
  `app/analysis/validation.py`. Names pass the `name()` allow-list from
  `mapping.yaml`, values are query parameters and operators come from a fixed
  lookup. Mark them ignored with that reason.

## 8. Suggested next steps

To be agreed with the supervisor; listed in a sensible order.

1. **Healix:** it is the production environment, so do not use it until the
   supervisor confirms (December 2026: build and test everything in Community
   Edition first, because of cost). When cleared, deploy following
   [`databricks-app.md`](databricks-app.md) section 4, rerun the reference
   study and the Genie One evaluation questions, and record the differences.
2. **Real-data mapping:** confirm the tables and columns for each role in
   `mapping.yaml`, how diagnoses are coded, and how values such as sex are
   spelled.
3. **Skill:** add the cohort-definition skill in Genie Code and Genie One
   ([`databricks-app.md`](databricks-app.md) section 2b), run the test in
   section 3, then map Healix's lab table, if it has one, and check its test
   names and units against the skill's reference file.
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
