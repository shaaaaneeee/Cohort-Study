"""The cohort-builder and study MCP tools.

Cohort tools, in the order an agent uses them:

    describe_tables   the user's tables: columns, types, and the labels actually stored
    check_mapping     where patients, conditions and measures are, in the user's own columns
    preview_cohort    read-only: patients left after each criterion, and a confirmation code
    build_cohort      creates the cohort table, only with the code from a preview, and verifies it

Study table (app/study_table.py):

    preview_study_table  read-only: the cohort as one row per patient for a study; a code
    build_study_table    creates it, only with that code, and verifies it

Study tools (the rwe-cohortstudy workflow and guardrails, see app/study.py):

    define_study      the study question (PICO) and its columns, checked; a confirmation code
    check_balance     propensity score, common support, 1:1 matching, balance (read-only)
    estimate_effect   the effect with 95% CI and an E-value, only once balance holds

The tools work on any dataset: nothing is configured per dataset, the mapping travels with
every call. The method lives here, not in the agent: the agent supplies the user's choices,
the server writes and runs the SQL.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from app import __version__
from app import cohort as cd
from app import study as sd
from app import study_table as st
from app.mcp_protocol import McpServer, caller_email

log = logging.getLogger(__name__)

# Runs one SQL statement; returns (column names, rows).
Runner = Callable[[str], tuple[list[str], Sequence[Sequence[Any]]]]

MAX_VALUES = 30

INSTRUCTIONS = """\
Cohort builder: turns a description of a patient population into a cohort table on the user's
own data, with every definitional choice made by the user. Work in this order:

1. describe_tables on the user's tables. Use only the columns and labels it shows.
2. check_mapping: say where patients, the index date, conditions and each measure are. Show the
   user the plain-English mapping it returns and ask them to confirm or correct it.
3. Ask the user every open choice: cut-off and operator, how repeated readings combine
   (mean, max, min, latest, count), the time window, age bounds. Never choose for them, never
   reuse a choice from memory or an earlier chat, and treat a skipped or timed-out question,
   or "you decide", as no answer: ask again or stop.
4. preview_cohort. Show the user the definition and the patients left after each criterion,
   including how many had no reading. If the cohort is too small, tell them and let them choose
   (another cut-off they pick, drop a criterion, or stop): never loosen or swap a criterion
   yourself, and never invent a cut-off.
5. build_cohort only after the user says yes to that exact definition, with the
   confirmation_code from its preview. A condition with "exclude": true keeps only patients
   without it (e.g. prior cancer before the index date). Tables can only be written to the
   schemas this server allows; if a name is refused, ask the user for one there. Report the
   numbers exactly as the tool returns them.

If a tool answers ok: false with problems, fix those (asking the user for anything that is
their choice) and call it again. If a tool fails (a tool error, a sign-in or token error, a
timeout), stop and tell the user what failed; they can retry. Do not keep calling it with
changed arguments to get past the error. Never build or check the cohort with your own SQL instead: that skips
the checks these tools make.

Condition labels are matched exactly as stored; never translate them into codes the data does
not contain. A patient with no reading fails that criterion; missing is never treated as 0.

Study (comparing an outcome between an intervention and a comparator group in a cohort table),
following the rwe-cohortstudy workflow:

6. preview_study_table, then build_study_table (with its confirmation_code): from the built
   cohort, a one-row-per-patient table with study_group, index_date (time zero), baseline
   covariates (only before time zero) and the outcome (only after it). Which table defines the
   intervention group, the comparator's time zero, the outcome window and the look-back are the
   user's choices: ask each, never fill one in.
7. define_study: the user states the question, population, intervention, comparator, outcome and
   follow-up, which column and value mean the intervention group, the outcome column, the
   baseline covariates, and the method: matching (with its caliper) or inverse probability
   weighting (with its estimand, ATE or ATT). Ask for each; never fill one in yourself. Ask the user
   to confirm every covariate was measured before time zero (treatment start): never put a
   post-treatment variable in. Show the summary and choices_to_confirm; wait for a yes.
8. check_balance with that confirmation_code. Show the stages (including how many patients were
   outside common support and trimmed), the PS model and the balance table.
9. estimate_effect only if balance holds (every SMD < 0.1). If it does not, tell the user which
   covariates are unbalanced and let them choose: another caliper, the other method (matching or
   weighting), dropping a covariate, or stop.
   Drop a covariate only if the user explicitly agrees to drop that one; never drop or swap one
   yourself, and say in the report which covariates were dropped to reach balance.
   Report every estimate with its 95% CI and the E-value, exactly as returned. Never present
   the unadjusted numbers as an effect, and never compute an effect with your own code.
"""

TABLES = {"type": "array", "description": "Tables as catalog.schema.table.",
          "items": {"type": "string"}}
MAPPING = {"type": "object", "description": (
    "Where things are in the user's tables. patients: {table, patient_id, birth_date?, sex?, "
    "attributes?: [columns]}. index?: {table, patient_id, date}. conditions?: {table, "
    "patient_id, code, vocab?, date?}. measures?: [{name, table, patient_id, value, date?, "
    "test_col?, test_value?, aggregation: mean|max|min|latest|count, window_days?: [from, to] "
    "days from the index date}]. aggregation and window_days are the user's choices.")}
CRITERIA = {"type": "array", "description": (
    "What a patient must meet, all required, in this order. Each item is one of: "
    "{kind: condition, labels: [exact labels], vocab?, before_index?}, "
    "{kind: measure, measure: <mapped name>, op, value}, {kind: age, min?, max?}, "
    "{kind: sex, values: [exact values]}, {kind: attribute, column, op, value}. "
    "op is one of > >= < <= = !=. Every op and value is the user's choice."),
    "items": {"type": "object"}}

STUDY = {"type": "object", "description": (
    "The study, every value the user's choice. design: {question, population, intervention, "
    "comparator, outcome, follow_up} (plain words). cohort_table: catalog.schema.table, one row "
    "per patient. patient_id: column. treatment: {column, treated_value} (the value meaning the "
    "intervention group; all others are the comparator). outcome: {column, type: binary|continuous}. "
    "covariates: [baseline confounder columns]. covariates_before_time_zero: true only once the "
    "user confirmed it. method: 'matching' or 'ipw' (the user's choice). caliper (matching only): max "
    "match distance in SD of logit(PS), e.g. 0.2. estimand (ipw only): 'ATE' or 'ATT'.")}
CODE = {"type": "string", "description": "From define_study for this exact study."}
STUDY_TABLE = {"type": "object", "description": (
    "How to turn a built cohort into a study table; every value is the user's choice. "
    "cohort_table: from build_cohort. mapping: the cohort's mapping (patients, conditions). "
    "intervention: {table, patient_id, date}: patients in it are the intervention group, time zero "
    "= their earliest date. comparator_index: time zero for everyone else, {fixed_date: 'YYYY-MM-DD'} "
    "or {table, patient_id, date}. outcome: {name, table, patient_id, date, test_col?, test_value?, "
    "window_days: [from>=0, to] days after time zero, type: binary|count}. covariates: {age: bool, "
    "sex: bool, attributes: [..], conditions: [{name, labels: [as stored]}], prior_events_days: int "
    "or null}; all measured before time zero.")}


def build_mcp(run: Runner, dialect: cd.Dialect = cd.DATABRICKS,
              output_schemas: Sequence[str] = ()) -> McpServer:
    mcp = McpServer("cohort-builder", __version__, INSTRUCTIONS)
    allowed = sorted({s.strip().lower() for s in output_schemas if s.strip()})

    def output_problem(output_table: str) -> str | None:
        """Tables are written only to the schemas the app is configured for (a sandbox)."""
        schema = ".".join(output_table.split(".")[:2]).lower()
        if schema in allowed:
            return None
        return (f"{output_table} is outside the schemas this server may write to "
                f"({', '.join(allowed) or 'none configured'}). Ask the user for a table name in one of them.")

    def schema_of(tables: list[str]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for t in tables:
            try:
                cols, _ = run(f"SELECT * FROM {cd.table(t)} LIMIT 0")
                out[t] = list(cols)
            except Exception:
                log.info("table not readable", extra={"table": t})
                out[t] = []
        return out

    @mcp.tool({"tables": TABLES})
    def describe_tables(tables: list) -> dict[str, Any]:
        """Step 1. The user's tables: row count, every column with its type, and for text
        columns the values actually stored (up to 30), e.g. condition names and lab test names.
        Read-only. Build the mapping from what this shows, not from assumptions."""
        if not tables or not all(isinstance(t, str) for t in tables):
            return {"ok": False, "error": "Give the tables as a list of catalog.schema.table names."}
        try:
            names = [cd.table(t) for t in tables]
        except cd.DefinitionError as e:
            return {"ok": False, "error": " ".join(e.problems)}
        result = []
        for t in names:
            try:
                cols, _ = run(f"SELECT * FROM {t} LIMIT 0")
                _, count = run(f"SELECT COUNT(*) FROM {t}")
            except Exception:
                result.append({"table": t, "error": "Not found, or the app cannot read it."})
                continue
            columns = []
            for col in cols:
                entry: dict[str, Any] = {"name": col}
                try:
                    _, vals = run(f"SELECT DISTINCT {cd.ident(col)} FROM {t} "
                                  f"WHERE {cd.ident(col)} IS NOT NULL LIMIT {MAX_VALUES + 1}")
                except Exception:
                    vals = []
                sample = [v[0] for v in vals]
                if sample and all(isinstance(v, str) for v in sample):
                    entry["values"] = sample[:MAX_VALUES] if len(sample) <= MAX_VALUES else \
                        f"more than {MAX_VALUES} distinct values"
                elif sample:
                    entry["example"] = sample[0]
                columns.append(entry)
            result.append({"table": t, "rows": int(count[0][0]), "columns": columns})
        return {"ok": True, "tables": result,
                "next": "Propose a mapping from these columns and call check_mapping."}

    @mcp.tool({"mapping": MAPPING})
    def check_mapping(mapping: dict) -> dict[str, Any]:
        """Step 2. Checks the mapping against the tables and returns it in plain words.
        Read-only. Show the summary to the user and ask them to confirm or correct it."""
        problems = cd.mapping_problems(mapping)
        if not problems:
            problems = cd.mapping_problems(mapping, schema_of(sorted(cd.mapping_columns(mapping))))
        if problems:
            return {"ok": False, "problems": problems}
        return {"ok": True, "mapping": cd.describe_mapping(mapping),
                "next": "Show this to the user and ask them to confirm or correct it."}

    @mcp.tool({"mapping": MAPPING, "criteria": CRITERIA})
    def preview_cohort(mapping: dict, criteria: list) -> dict[str, Any]:
        """Step 4. Read-only: the definition in plain words, patients left after each
        criterion (and how many had no reading for a measure), and a confirmation_code.
        Show it all to the user and ask them to confirm before build_cohort."""
        try:
            cd.validate(mapping, criteria)
        except cd.DefinitionError as e:
            return {"ok": False, "problems": e.problems}
        problems = cd.mapping_problems(mapping, schema_of(sorted(cd.mapping_columns(mapping))))
        if problems:
            return {"ok": False, "problems": problems}
        absent: list[str] = []
        for c in criteria:
            if c["kind"] == "condition":
                _, rows = run(cd.labels_present_sql(c, mapping, dialect))
                present = {r[0] for r in rows}
                missing = [x for x in c["labels"] if x not in present]
                if len(missing) == len(c["labels"]) and c.get("exclude"):
                    absent += missing  # an exclusion nobody has removes no one: a warning, not an error
                    continue
                if len(missing) == len(c["labels"]):
                    return {"ok": False, "problems": [
                        f"None of {c['labels']} is stored in the conditions table. Use labels "
                        "exactly as describe_tables shows them; do not substitute codes."]}
                absent += missing
        cols, rows = run(cd.attrition_sql(mapping, criteria, dialect))
        row = dict(zip(cols, rows[0], strict=True))
        steps = [{"step": "All patients", "patients": int(row["n0"])}]
        for k, c in enumerate(criteria, 1):
            step = {"step": cd.describe_criterion(c, mapping), "patients": int(row[f"n{k}"]),
                    "removed": int(row[f"n{k - 1}"]) - int(row[f"n{k}"])}
            if f"missing{k}" in row:
                step["of_which_no_reading"] = int(row[f"missing{k}"])
            steps.append(step)
        size = steps[-1]["patients"]
        warnings = []
        if absent:
            warnings.append(f"Not in the data, so they match no one: {absent}.")
        if size < cd.MIN_COHORT:
            warnings.append(
                f"Only {size} patients (fewer than {cd.MIN_COHORT}). Tell the user and let them "
                "choose: another cut-off they pick, dropping a criterion, or stopping. Do not "
                "change or try other criteria yourself, and do not invent a cut-off.")
        return {"ok": True,
                "mapping": cd.describe_mapping(mapping),
                "definition": [cd.describe_criterion(c, mapping) for c in criteria],
                "choices_to_confirm": cd.choices(mapping, criteria),
                "attrition": steps,
                "cohort_size": size,
                "warnings": warnings,
                "confirmation_code": cd.definition_code(mapping, criteria),
                "next": ("Show the user the definition, these counts and every item in "
                         "choices_to_confirm. Any choice the user did not make themselves (how "
                         "readings are combined, the window, the cut-off and operator) must be "
                         "asked, not assumed. Call build_cohort only after they say yes.")}

    @mcp.tool({"mapping": MAPPING, "criteria": CRITERIA,
               "output_table": {"type": "string", "description": "New table, catalog.schema.table."},
               "confirmation_code": {"type": "string",
                                     "description": "From preview_cohort for this exact definition."}})
    def build_cohort(mapping: dict, criteria: list, output_table: str,
                     confirmation_code: str) -> dict[str, Any]:
        """Step 5. Creates the cohort table (one row per patient_id) and verifies it matches the
        definition exactly. Only after the user confirmed the preview, with its
        confirmation_code. Returns the SQL so the cohort can be rebuilt the same way."""
        try:
            cd.validate(mapping, criteria)
            cd.table(output_table)
        except cd.DefinitionError as e:
            return {"ok": False, "problems": e.problems}
        if confirmation_code != cd.definition_code(mapping, criteria):
            return {"ok": False, "error": (
                "This definition has not been confirmed. Call preview_cohort with it, show the "
                "user the result, and build only after they say yes, with that confirmation_code.")}
        sources = {t.lower() for t in cd.mapping_columns(mapping)}
        if output_table.lower() in sources:
            return {"ok": False, "error": "output_table is one of the source tables; pick a new name."}
        guard = output_problem(output_table)
        if guard:
            return {"ok": False, "error": guard}
        sql = cd.build_sql(mapping, criteria, output_table, dialect)
        run(sql)
        cols, rows = run(cd.verify_sql(mapping, criteria, output_table, dialect))
        check = dict(zip(cols, rows[0], strict=True))
        extra, missing, n = int(check["extra"]), int(check["missing"]), int(check["n"])
        readable_by = None
        grant = cd.grant_read_sql(output_table, caller_email.get() or "")
        if grant:
            try:
                run(grant)
                readable_by = caller_email.get()
            except Exception:
                log.warning("could not grant read access on the new cohort table", exc_info=True)
        return {"ok": extra == 0 and missing == 0,
                "output_table": output_table,
                "patients": n,
                "readable_by": readable_by or "the app only (no signed-in user to grant to)",
                "verified": f"{extra} patients in the table but not the definition, "
                            f"{missing} in the definition but not the table",
                "definition": {"mapping": mapping, "criteria": criteria,
                               "confirmation_code": confirmation_code},
                "sql": sql,
                "next": "Report these numbers exactly as given. The sql rebuilds the same cohort."}

    def _study_table_check(spec: Any) -> dict[str, Any] | None:
        p = st.problems(spec)
        if p:
            return {"ok": False, "problems": p}
        need = st.required_columns(spec)
        have = schema_of(sorted(need))
        problems = []
        for tbl, cols in sorted(need.items()):
            got = {c.lower() for c in have.get(tbl, [])}
            if not got:
                problems.append(f"Table {tbl} was not found, or the app cannot read it.")
                continue
            missing = sorted(c for c in cols if c.lower() not in got)
            if missing:
                problems.append(f"Table {tbl} has no column {', '.join(missing)}.")
        return {"ok": False, "problems": problems} if problems else None

    @mcp.tool({"spec": STUDY_TABLE})
    def preview_study_table(spec: dict) -> dict[str, Any]:
        """Step 6a. Read-only. From a built cohort, the study table that would be made: one row
        per patient with study_group (intervention / comparator), index_date (time zero), the
        baseline covariates (all measured before time zero) and the outcome (only after it).
        Returns the plan in plain words, patients and outcome rate per group (descriptive only),
        the choices to confirm, and a confirmation_code."""
        err = _study_table_check(spec)
        if err:
            return err
        try:
            cols, rows = run(st.preview_sql(spec, dialect))
        except Exception:
            log.warning("study table preview failed", exc_info=True)
            return {"ok": False, "error": (
                "The warehouse could not run the study-table query. A common cause is a column of "
                "the wrong type, e.g. a year column mapped as the conditions' date (map it as "
                "'year'). Tell the user what failed; do not work around it with your own SQL.")}
        groups, no_tz = {}, 0
        for r in rows:
            row = dict(zip(cols, r, strict=True))
            groups[row["study_group"]] = {"patients": int(row["patients"]),
                                          "outcome_mean": round(float(row["outcome_mean"] or 0), 4)}
            no_tz = int(row["no_time_zero"] or 0)
        warnings = []
        for g in st.GROUPS:
            n = groups.get(g, {}).get("patients", 0)
            if n < sd.MIN_PER_GROUP:
                warnings.append(f"Only {n} patients in the {g} group (need {sd.MIN_PER_GROUP} to compare). "
                                "Tell the user; they decide what to change.")
        if no_tz:
            warnings.append(f"{no_tz} cohort patients have no time zero and are left out.")
        return {"ok": True, "plan": st.describe(spec), "choices_to_confirm": st.choices(spec),
                "groups": groups, "covariate_columns": st.covariate_columns(spec),
                "warnings": warnings,
                "note": "Outcome rates here are unadjusted and descriptive only, not an effect.",
                "confirmation_code": st.code(spec),
                "next": ("Ask the user about every item in choices_to_confirm, saying which ones you "
                         "filled in yourself. Call build_study_table only after they say yes.")}

    @mcp.tool({"spec": STUDY_TABLE,
               "output_table": {"type": "string", "description": "New table, catalog.schema.table."},
               "confirmation_code": {"type": "string",
                                     "description": "From preview_study_table for this exact spec."}})
    def build_study_table(spec: dict, output_table: str, confirmation_code: str) -> dict[str, Any]:
        """Step 6b. Creates the study table, only with the code from its preview, and verifies it
        (0 extra, 0 missing patients). Returns what define_study needs and the SQL."""
        err = _study_table_check(spec)
        if err:
            return err
        try:
            cd.table(output_table)
        except cd.DefinitionError as e:
            return {"ok": False, "problems": e.problems}
        if confirmation_code != st.code(spec):
            return {"ok": False, "error": (
                "This study table has not been confirmed. Call preview_study_table with it, show the "
                "user the result, and build only after they say yes, with that confirmation_code.")}
        if output_table.lower() in {t.lower() for t in st.required_columns(spec)}:
            return {"ok": False, "error": "output_table is one of the source tables; pick a new name."}
        guard = output_problem(output_table)
        if guard:
            return {"ok": False, "error": guard}
        sql = st.build_sql(spec, output_table, dialect)
        run(sql)
        cols, rows = run(st.verify_sql(spec, output_table, dialect))
        check = dict(zip(cols, rows[0], strict=True))
        extra, missing, n = int(check["extra"]), int(check["missing"]), int(check["n"])
        readable_by = None
        grant = cd.grant_read_sql(output_table, caller_email.get() or "")
        if grant:
            try:
                run(grant)
                readable_by = caller_email.get()
            except Exception:
                log.warning("could not grant read access on the new study table", exc_info=True)
        o = spec["outcome"]
        return {"ok": extra == 0 and missing == 0, "output_table": output_table, "patients": n,
                "verified": f"{extra} extra, {missing} missing",
                "readable_by": readable_by or "the app only (no signed-in user to grant to)",
                "for_define_study": {
                    "cohort_table": output_table, "patient_id": "patient_id",
                    "treatment": {"column": "study_group", "treated_value": "intervention"},
                    "outcome": {"column": o["name"],
                                "type": "binary" if o["type"] == "binary" else "continuous"},
                    "covariate_columns": st.covariate_columns(spec)},
                "sql": sql,
                "next": ("Report these numbers. For the study, use for_define_study in define_study; "
                         "the design (question, follow-up), the covariates to adjust for and the "
                         "method (matching with a caliper, or weighting with an estimand) are still the user's to "
                         "confirm there.")}

    @mcp.tool({"study": STUDY})
    def define_study(study: dict) -> dict[str, Any]:
        """Step 6 (rwe-cohortstudy steps 1-3). Checks the study definition against the cohort
        table and returns it in plain words, the choices the user must confirm, the group sizes,
        and a confirmation_code. Read-only. Show it all and wait for the user's yes."""
        err, loaded = _load(study)
        if err:
            return err
        _, sizes = loaded
        return {"ok": True, "study": sd.describe(study), "choices_to_confirm": sd.choices(study),
                "sizes": sizes, "confirmation_code": sd.code(study),
                "next": ("Ask the user about every item in choices_to_confirm as a question, and say "
                         "which ones you filled in yourself rather than the user: the covariates "
                         "(and that each was measured before time zero) and the method with its caliper or estimand are the "
                         "user's decisions. Call check_balance with the confirmation_code only after "
                         "the user has answered each one.")}

    @mcp.tool({"study": STUDY, "confirmation_code": CODE})
    def check_balance(study: dict, confirmation_code: str) -> dict[str, Any]:
        """Step 7 (rwe-cohortstudy steps 4-6). Propensity score, common support (patients outside
        it are trimmed and counted), 1:1 nearest-neighbour matching on logit(PS) with the user's
        caliper, or inverse probability weights (ATE or ATT) with effective sample sizes, and the
        balance table (SMD before and after). Read-only; no effect is estimated."""
        err, loaded = _load(study, confirmation_code)
        if err:
            return err
        try:
            result = sd.analyse(*loaded, study)
        except sd.StudyError as e:
            return {"ok": False, "problems": e.problems}
        report = result["report"]
        return {"ok": True, **report, "next": (
            "Show the user the stages, the PS model and the balance table. "
            + ("Balance holds: estimate_effect can run." if report["balanced"] else
               f"Balance does NOT hold for {report['unbalanced_covariates']}: do not estimate an "
               "effect. Let the user choose: another caliper, the other method, dropping a covariate (only one the "
               "user explicitly agrees to drop; never drop one yourself), or stop."))}

    @mcp.tool({"study": STUDY, "confirmation_code": CODE})
    def estimate_effect(study: dict, confirmation_code: str) -> dict[str, Any]:
        """Step 8 (rwe-cohortstudy steps 7-9). Re-runs the matching and refuses unless every
        covariate is balanced (SMD < 0.1). Then the outcome model on the matched sample:
        binary -> odds ratio, risk ratio, risk difference; continuous -> mean difference; each
        with a 95% CI (robust SE) and an E-value for unmeasured confounding."""
        err, loaded = _load(study, confirmation_code)
        if err:
            return err
        try:
            result = sd.analyse(*loaded, study)
            report = result["report"]
            if not report["balanced"]:
                return {"ok": False, "error": (
                    f"Balance does not hold (SMD >= {sd.SMD_LIMIT} for "
                    f"{report['unbalanced_covariates']}), so no effect is reported (guardrail 3). "
                    "Show the user the balance table from check_balance and let them choose."),
                    "balance": report["balance"]}
            est = sd.effect(result["m"], result["x_m"], study["covariates"], study["outcome"]["type"])
        except sd.StudyError as e:
            return {"ok": False, "problems": e.problems}
        return {"ok": True, "study": sd.describe(study), "effect": est,
                "matched_pairs": len(result["m"]) // 2, **report,
                "next": ("Report the estimates, 95% CIs and E-value exactly as given, with the "
                         "stages and balance table. The E-value is how strongly an unmeasured "
                         "confounder would need to be linked to both treatment and outcome to "
                         "explain the result away.")}

    def _load(study: Any, confirmation_code: str | None = None) -> tuple[dict[str, Any] | None, tuple]:
        """(problem, ()) or (None, (analysis table, sizes))."""
        err = _check(study, confirmation_code)
        if err:
            return err, ()
        table = cd.table(study["cohort_table"])
        cols, rows = run(f"SELECT {', '.join(cd.ident(c) for c in sd.columns(study))} FROM {table} "
                         f"LIMIT {sd.MAX_ROWS + 1}")
        if len(rows) > sd.MAX_ROWS:
            return {"ok": False, "problems": [f"More than {sd.MAX_ROWS} rows; too large for this tool."]}, ()
        try:
            return None, sd.frame(list(cols), rows, study)
        except sd.StudyError as e:
            return {"ok": False, "problems": e.problems}, ()

    def _check(study: Any, confirmation_code: str | None) -> dict[str, Any] | None:
        p = sd.problems(study)
        if p:
            return {"ok": False, "problems": p}
        if confirmation_code is not None and confirmation_code != sd.code(study):
            return {"ok": False, "error": (
                "This study definition has not been confirmed. Call define_study with it, show "
                "the user the result, and continue only after they say yes, with its code.")}
        try:
            table = cd.table(study["cohort_table"])
            for c in sd.columns(study):
                cd.ident(c)
            have = set(schema_of([study["cohort_table"]])[study["cohort_table"]])
        except cd.DefinitionError as e:
            return {"ok": False, "problems": e.problems}
        missing = [c for c in sd.columns(study) if c not in have]
        if not have:
            return {"ok": False, "problems": [f"{table} not found, or the app cannot read it."]}
        if missing:
            return {"ok": False, "problems": [f"Not columns of {table}: {missing}."]}
        return None

    return mcp
