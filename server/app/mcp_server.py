"""The cohort-builder MCP tools.

Four tools, in the order an agent uses them:

    describe_tables   the user's tables: columns, types, and the labels actually stored
    check_mapping     where patients, conditions and measures are, in the user's own columns
    preview_cohort    read-only: patients left after each criterion, and a confirmation code
    build_cohort      creates the cohort table, only with the code from a preview, and verifies it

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
   confirmation_code from its preview. Report the numbers exactly as the tool returns them.

If a tool fails (an error, a sign-in or token error, a timeout), stop and tell the user what
failed; they can retry. Never build or check the cohort with your own SQL instead: that skips
the checks these tools make.

Condition labels are matched exactly as stored; never translate them into codes the data does
not contain. A patient with no reading fails that criterion; missing is never treated as 0.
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


def build_mcp(run: Runner, dialect: cd.Dialect = cd.DATABRICKS) -> McpServer:
    mcp = McpServer("cohort-builder", __version__, INSTRUCTIONS)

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

    return mcp
