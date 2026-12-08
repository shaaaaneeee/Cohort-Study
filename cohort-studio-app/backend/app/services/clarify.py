"""What a study draft still leaves open, so an agent can ask instead of assuming.

Left alone, an agent calling the MCP tools (Genie One, Genie Code, the AI
Playground) does not ask the user: in tests it stated its own assumptions and
ran. review() turns a partial draft
into the questions the user should answer, each with ready-made options. An
option carries the change it makes to the draft, so the agent can apply the
answer without guessing at the schema.

Lab-value criteria ("uncontrolled HbA1c", "obese") are the same idea: the
draft names the test, and review() asks which cut-off to use, offering the
Singapore ones in app/core/thresholds.py. It never picks one.

summary() describes a finished draft in plain words, for the user to confirm,
and confirmation_code() fingerprints it: run_study only runs the exact study
the user confirmed.
"""

import hashlib
import json
from typing import Any

from app.core import thresholds
from app.schemas.study import StudySpec

FOLLOW_UPS = [(6, "6 months"), (12, "12 months (default)"), (24, "24 months")]

# (aggregation, option shown to the user, feature label); {label} is the
# source's label as written in the mapping, e.g. "ED attendances".
MEASURES = [
    ("count", "Number of {label}", "{label}"),
    ("binary", "Any {label}, yes or no", "Any {label}"),
    ("time_to_first", "Time to the first of the {label}", "Time to first of the {label}"),
]


def _feature(
    source: dict, aggregation: str, months: int, role: str, label: str, start: int = 1
) -> dict:
    window = {"from": start, "to": start + months - 1, "unit": "months"}
    if role == "covariate":
        window = {"from": -months, "to": -1, "unit": "months"}
    return {
        "name": f"{source['name']}_{aggregation}_{role}"[:60].lower(),
        "label": label,
        "source": source["name"],
        "window": window,
        "aggregation": aggregation,
        "role": role,
    }


def _event_sources(meta: dict) -> list[dict]:
    """Event sources recorded by day: the ones an outcome or a prior-use covariate can count.

    Measurement sources (lab results) are left out: counting readings says how
    often a patient was tested, not how they are doing.
    """
    return [
        s
        for s in meta["sources"]
        if s.get("granularity") == "day" and s.get("kind", "events") == "events"
    ]


def _measurement_sources(meta: dict) -> dict[str, dict]:
    return {s["name"]: s for s in meta["sources"] if s.get("kind") == "measurements"}


OPERATOR_WORDS = {">": "above", ">=": "at or above", "<": "below", "<=": "at or below"}


def lab_feature(source: dict, test: str) -> dict:
    """An inclusion criterion on one lab test, with the cut-off still to be chosen.

    The mean of the readings in the 12 months before enrolment. keep_if is
    left out on purpose: review() then asks the user which cut-off to use.
    """
    months = thresholds.DEFAULT_LOOKBACK_MONTHS
    measure = next(iter(m["name"] for m in source["measures"]))
    return {
        "name": f"lab_{test}".lower().replace(" ", "_").replace("-", "_")[:60],
        "label": f"{test} (cut-off to be chosen)",
        "source": source["name"],
        "filters": {source["test"]: [test]},
        "window": {"from": -months, "to": -1, "unit": "months"},
        "aggregation": thresholds.DEFAULT_AGGREGATION,
        "measure": measure,
        "role": "inclusion",
    }


def _cutoff_questions(features: list[dict], meta: dict) -> list[dict[str, Any]]:
    """One question per lab criterion that has no cut-off yet."""
    measurement = _measurement_sources(meta)
    questions: list[dict[str, Any]] = []
    for f in features:
        source = measurement.get(f.get("source", ""))
        if source is None or f.get("role") != "inclusion" or f.get("keep_if"):
            continue
        tests = (f.get("filters") or {}).get(source["test"]) or []
        test = tests[0] if len(tests) == 1 else None
        entry = thresholds.find_threshold(test) if test else None
        months = abs((f.get("window") or {}).get("from", thresholds.DEFAULT_LOOKBACK_MONTHS))
        aggregation = f.get("aggregation", thresholds.DEFAULT_AGGREGATION)
        how = f"{aggregation} of the readings in the {months} months before enrolment"
        if entry is None:
            questions.append(
                {
                    "id": f"cutoff_{f.get('name')}",
                    "question": f"What cut-off should define the {test or 'lab'} criterion, "
                    f"and in which direction (above or below)? It is applied to the {how}.",
                    "options": [],
                    "default": None,
                    "why": "No standard cut-off is registered for this test. Ask the user for the "
                    "number and the direction and set keep_if to it; never choose one yourself.",
                }
            )
            continue
        unit = entry.unit if entry.unit == "%" else f" {entry.unit}"
        options = []
        for c in entry.cutoffs:
            words = OPERATOR_WORDS.get(c.op, c.op)
            options.append(
                {
                    "label": c.label,
                    "update_feature": {
                        "name": f.get("name"),
                        "keep_if": {"op": c.op, "value": c.value},
                        "label": f"{entry.test} {words} {c.value:g}{unit} "
                        f"({aggregation}, {months} months before)",
                    },
                }
            )
        why = (
            "These are different patients, so the choice changes the study. Patients with no "
            f"{entry.test} reading in the window are left out. Any other value is fine too: "
            "set keep_if to it."
        )
        if entry.note:
            why = f"{entry.note} {why}"
        questions.append(
            {
                "id": f"cutoff_{f.get('name')}",
                "question": f"Which cut-off should define the {entry.test} criterion? "
                f"It is applied to the {how}.",
                "options": options,
                "default": None,
                "why": why,
            }
        )
    return questions


def review(
    draft: dict[str, Any],
    meta: dict,
    condition_values: list[str],
    lab_tests: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """The open choices in a (possibly partial) draft, as questions with options.

    lab_tests maps each measurements source to the test names in its data.
    """
    features = draft.get("features") or []
    roles = [f.get("role") for f in features]
    questions: list[dict[str, Any]] = []

    exposures = meta["exposures"]
    if not draft.get("exposure"):
        questions.append(
            {
                "id": "exposure",
                "question": "Which programme (exposure) should be evaluated?",
                "options": [
                    {"label": e["label"], "set": {"exposure": e["name"]}} for e in exposures
                ],
                "default": exposures[0]["name"] if len(exposures) == 1 else None,
            }
        )

    if "outcome" not in roles:
        options = []
        for source in _event_sources(meta):
            label = source["label"]
            for aggregation, text, feature_label in MEASURES:
                options.append(
                    {
                        "label": text.format(label=label),
                        "add_feature": _feature(
                            source,
                            aggregation,
                            12,
                            "outcome",
                            f"{feature_label.format(label=label)} in the 12 months after",
                        ),
                    }
                )
        questions.append(
            {
                "id": "outcome",
                "question": "What outcome should be measured after enrolment?",
                "options": options,
                "default": options[0]["label"] if options else None,
                "why": "The outcome decides the model: a count gives a rate ratio, yes/no an "
                "odds ratio, time to first event a hazard ratio.",
            }
        )
        questions.append(
            {
                "id": "follow_up",
                "question": "How long should patients be followed up?",
                "options": [
                    {"label": text, "outcome_window": {"from": 1, "to": m, "unit": "months"}}
                    for m, text in FOLLOW_UPS
                ],
                "default": "12 months (default)",
            }
        )

    has_covariates = bool(draft.get("person_covariates")) or "covariate" in roles
    if not has_covariates:
        options = [
            {"label": "Age and gender (default)", "set": {"person_covariates": ["age", "gender"]}},
            {
                "label": "Age, gender and ethnicity",
                "set": {"person_covariates": ["age", "gender", "ethnicity"]},
            },
        ]
        for source in _event_sources(meta):
            label = source["label"]
            options.append(
                {
                    "label": f"Also {label} in the 12 months before",
                    "add_feature": _feature(
                        source,
                        "count",
                        12,
                        "covariate",
                        f"{label} in the 12 months before",
                    ),
                }
            )
        questions.append(
            {
                "id": "covariates",
                "question": "What should the groups be matched and adjusted on? (several allowed)",
                "options": options,
                "default": "Age and gender (default)",
                "why": "Prior use matters most here: sicker patients enrol, so without it the "
                "programme can look harmful.",
            }
        )

    population_open = (
        draft.get("age_min") is None
        and draft.get("age_max") is None
        and not draft.get("person_filters")
        and "inclusion" not in roles
    )
    if population_open:
        population_options: list[dict[str, Any]] = [
            {"label": "Everyone in the data (default)", "set": {}},
            {"label": "Aged 65 and over", "set": {"age_min": 65}},
        ]
        condition = next((s for s in meta["sources"] if s["name"] == "condition"), None)
        if condition:
            for value in condition_values[:4]:
                population_options.append(
                    {
                        "label": f"Only patients with {value} before enrolment",
                        "add_feature": {
                            "name": f"has_{value}".lower().replace(" ", "_")[:60],
                            "label": f"{value} before enrolment",
                            "source": "condition",
                            "filters": {"condition_name": [value]},
                            # Any diagnosis in an earlier year: chronic conditions
                            # persist, so a short look-back would drop most patients.
                            "window": {"from": -100, "to": -1, "unit": "years"},
                            "aggregation": "binary",
                            "role": "inclusion",
                            "keep_if": {"op": "==", "value": 1},
                        },
                    }
                )
        for source_name, tests in (lab_tests or {}).items():
            lab_source = _measurement_sources(meta).get(source_name)
            if lab_source is None:
                continue
            for test in tests:
                entry = thresholds.find_threshold(test)
                if entry is None:
                    continue
                population_options.append(
                    {
                        "label": f"Only patients with an out-of-range {entry.test} "
                        "(the cut-off is chosen next)",
                        "add_feature": lab_feature(lab_source, test),
                    }
                )
        questions.append(
            {
                "id": "population",
                "question": "Should the study be limited to a group of patients?",
                "options": population_options,
                "default": "Everyone in the data (default)",
            }
        )

    questions += _cutoff_questions(features, meta)

    return {
        "open_questions": questions,
        "complete": not any(
            q["id"] in ("exposure", "outcome") or q["id"].startswith("cutoff_") for q in questions
        ),
        "next": (
            "Ask the user these questions, showing the options and the default. Do not pick "
            "answers yourself. Apply each answer to the draft, then call review_study again if "
            "you added a lab criterion (it then asks for the cut-off), else check_study."
            if questions
            else "Nothing is open. Call check_study and show the user its summary to confirm."
        ),
    }


def summary(spec: StudySpec, meta: dict) -> list[str]:
    """The study in plain words, one line per part, for the user to confirm."""
    labels = {e["name"]: e["label"] for e in meta["exposures"]}
    lines = [
        f"Programme: {labels.get(spec.exposure, spec.exposure)}, compared with similar non-members"
    ]
    population = []
    if spec.age_min is not None or spec.age_max is not None:
        population.append(f"age {spec.age_min or 0} to {spec.age_max or 'any'}")
    for field, values in spec.person_filters.items():
        population.append(f"{field} in {', '.join(values)}")
    population += [f.label for f in spec.features if f.role == "inclusion"]
    lines.append("Population: " + ("; ".join(population) if population else "everyone in the data"))
    covariates = list(spec.person_covariates) + [
        f.label for f in spec.features if f.role == "covariate"
    ]
    lines.append("Matched and adjusted on: " + (", ".join(covariates) if covariates else "nothing"))
    for f in spec.features:
        if f.role == "outcome":
            w = f.window
            lines.append(
                f"Outcome: {f.label} ({f.aggregation}), "
                f"{w.from_} to {w.to} {w.unit} after enrolment"
            )
    lines.append(f"Random seed: {spec.seed}")
    return lines


def confirmation_code(spec: StudySpec) -> str:
    """A fingerprint of the exact study, so run_study runs what the user confirmed."""
    canonical = json.dumps(spec.model_dump(mode="json", by_alias=True), sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()[:10]
