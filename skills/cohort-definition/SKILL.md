---
name: cohort-definition
description: Define who is in a Cohort Studio study (age, demographics, chronic conditions, lab values such as HbA1c, BMI or eGFR) by asking the user instead of guessing, using Singapore clinical cut-offs. Use with the Cohort Studio MCP tools whenever a question about a programme's effect names or implies a patient group, e.g. "for diabetics", "for the elderly", "patients with uncontrolled HbA1c", "obese patients".
---

# Cohort definition for Cohort Studio

This skill decides **who is in the study**. The Cohort Studio MCP server
decides everything else (outcome, follow-up, matching), checks the study and
runs it. This skill has no scripts: you write the criteria into the study
JSON and the MCP tools do the work, so it runs anywhere the MCP is connected,
including Genie One.

## Rules

1. **Never choose a criterion for the user.** Vague words have no single
   meaning: "elderly" may be 60+ or 65+, "uncontrolled HbA1c" may be above
   7.0%, above 8.0% or 9.0% and above. Offer the options and wait for the
   answer.
2. **Never guess a value's spelling.** Before filtering on a condition, a lab
   test or a person attribute, call `list_values` and use the value exactly
   as the data spells it. If the user's term is not in the data, say so and
   show what is there.
3. **Never write SQL or query the tables yourself.** Express every criterion
   in the study JSON; the MCP server builds and counts the cohort.
4. **Use the cut-offs in `references/singapore-thresholds.md`.** They follow
   Singapore guidelines. If the user wants a different value, use theirs. If
   a test has no listed cut-offs, ask the user for the number and the
   direction (above or below); never pick one.
5. **Say what each choice means.** When you offer cut-offs, say that a
   patient with no reading in the look-back window is left out.

## Workflow

1. **`describe_data`** (MCP). Note the exposures, the person attributes, the
   condition source, and the lab source (the one with `"kind": "measurements"`;
   its `test` field names the column that says which test a reading is).
2. **Find the population words** in the user's question: an age group, a
   demographic, a condition, a lab-value term.
3. **For each one:**
   - Ground the value with `list_values` (rule 2).
   - If it is vague, ask the user, offering the options below or in the
     reference file.
   - Turn the answer into a criterion with the templates below.
4. **If the question names no group**, ask: *"Should the study be limited to
   a group of patients?"* Options: everyone in the data (default); an age
   group; patients with a condition; patients with an out-of-range lab
   result. Then follow step 3 for the answer.
5. **Hand over to the MCP:** put the criteria in the draft and call
   `review_study` for the remaining questions (outcome, follow-up, matching).
   Then `check_study`: show the user the summary and the patient count after
   each criterion (the `attrition` steps), and ask them to confirm before
   `run_study`.

If the user wants to compare cut-offs by size (e.g. how many patients above
7.0% vs above 8.0%), call `check_study` once per option with the rest of the
study unchanged and show the counts. Do this only when asked: each call
queries the data.

## Criteria templates

All go into the StudySpec (`study_schema` from `describe_data`). Feature names
must be lower case letters, digits and underscores.

**Age** (in whole years at the index date):

```json
{"age_min": 65}
```

Ask before choosing an age for words like "elderly" or "older adults"
(common options: 60 and over, 65 and over).

**A person attribute** (values from `list_values` with source `person`):

```json
{"person_filters": {"gender": ["F"]}}
```

**A chronic condition diagnosed before enrolment** (values from
`list_values("condition", "condition_name")`). Conditions persist, so the
look-back covers all earlier years:

```json
{
  "name": "has_diabetes",
  "label": "diabetes before enrolment",
  "source": "condition",
  "filters": {"condition_name": ["diabetes"]},
  "window": {"from": -100, "to": -1, "unit": "years"},
  "aggregation": "binary",
  "role": "inclusion",
  "keep_if": {"op": "==", "value": 1}
}
```

For "without diabetes", use `"keep_if": {"op": "==", "value": 0}`.

**A lab value** (test names from `list_values` on the lab source and its
`test` dimension; cut-off from the reference file, chosen by the user). The
mean of the readings in the 12 months before enrolment:

```json
{
  "name": "lab_hba1c",
  "label": "HbA1c above 7.0% (mean, 12 months before)",
  "source": "lab_results",
  "filters": {"test_name": ["HbA1c"]},
  "window": {"from": -12, "to": -1, "unit": "months"},
  "aggregation": "mean",
  "measure": "value",
  "role": "inclusion",
  "keep_if": {"op": ">", "value": 7.0}
}
```

Write the chosen cut-off into the `label`, so the summary the user confirms
names it. One test per criterion; for two tests, add two criteria.

## What the MCP server enforces anyway

These hold even if a step above is missed: `check_study` refuses an inclusion
criterion without a `keep_if`, a lab criterion that names more than one test
or does not use `mean` or `max`, and any value that is not in the data;
`run_study` refuses a study the user has not confirmed. A patient with no
reading in a lab criterion's window fails it rather than counting as 0.

## Limitations

- The cut-off is applied to the **mean** of the last 12 months' readings.
  Clinicians often use the latest reading; that is not available yet.
- The reference cut-offs assume the data stores each test in the unit listed
  there (LDL in mmol/L). Check before relying on them with new data.
