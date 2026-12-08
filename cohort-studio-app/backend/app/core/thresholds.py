"""Singapore cut-offs for lab-value criteria, so vague terms become a choice, not a guess.

A user may ask for "patients with uncontrolled HbA1c" or "obese patients".
Those words have no single number: guidelines differ, and US or WHO
definitions differ from Singapore's. Left alone, an agent picks one quietly.
Here each lab test lists the cut-offs worth offering, from Singapore
guidelines where they exist. review_study shows them as options and the user
chooses; the server never picks one.

Adapted from the clinical threshold registry in Databricks' open-source
cohort-builder skill (vital-skills), with every cut-off changed to Singapore
standards. Each entry says what the US/WHO value was.

Sources:
  [ACE-DM]   ACE Clinical Guidance, T2DM: personalising management (May 2023):
             target HbA1c 7.0% or below for most patients.
  [HH]       HealthHub Diabetes Hub treatment targets (Nov 2023): HbA1c bands
             7.0 or below / 7.1 to 8.0 / 8.1 and above.
  [ACE-HTN]  ACE Clinical Guidance, Hypertension (Dec 2023): 130-139 high-normal,
             140-159 Grade 1, 160-179 Grade 2, 180 and above Grade 3.
  [ACE-LIP]  ACE Clinical Guidance, Lipid management (Dec 2023): LDL-C targets in
             mmol/L: below 1.8 if age over 40 or other CV risk factors, below 2.6
             if age 40 or under, or CKD.
  [HPB-OB]   HPB-MOH Clinical Practice Guidelines on Obesity 1/2016, Asian BMI
             bands: 23-27.4 overweight, 27.5-32.4 obese, 32.5-37.4 severely
             obese, 37.5 and above morbidly obese.
  [ACE-CKD]  ACE Clinical Guidance, CKD: early detection (Oct 2022): CKD if eGFR
             below 60 for 3 months or more (as KDIGO).

HEALIX (real data): the `names` of each test must include the spelling the
lab table uses (they are matched without regard to case), and the unit must
be the unit the table stores. Check both before relying on these cut-offs.
"""

from dataclasses import dataclass
from typing import Any

# How a reading is summarised over the look-back window before the cut-off is
# applied. The mean of the readings in the 12 months before enrolment smooths
# out one-off highs and lows. A patient with no reading in the window has no
# value, so fails the criterion rather than counting as 0.
DEFAULT_AGGREGATION = "mean"
DEFAULT_LOOKBACK_MONTHS = 12


@dataclass(frozen=True)
class Cutoff:
    label: str
    op: str
    value: float


@dataclass(frozen=True)
class LabThreshold:
    """The cut-offs offered for one lab test."""

    test: str  # canonical name, also the value the synthetic data uses
    names: tuple[str, ...]  # spellings that mean this test, compared case-insensitively
    unit: str
    terms: tuple[str, ...]  # how users tend to describe an out-of-range result
    cutoffs: tuple[Cutoff, ...]
    sources: tuple[str, ...]
    note: str = ""


LAB_THRESHOLDS = (
    # Added the >7.0% option (Singapore ACE target) and listed it first.
    # Used to be (skill, US): >8.0% and >=9.0% only. Both stay as options;
    # >8.0 matches HealthHub's "8.1 and above" band at one decimal place.
    LabThreshold(
        test="HbA1c",
        names=("HbA1c", "Hb A1c", "HBA1C", "A1C", "Glycated haemoglobin", "Glycated hemoglobin"),
        unit="%",
        terms=("uncontrolled diabetes", "uncontrolled HbA1c", "poorly controlled diabetes"),
        cutoffs=(
            Cutoff("Above 7.0% (above the Singapore ACE target)", ">", 7.0),
            Cutoff("Above 8.0% (common clinical 'uncontrolled'; HealthHub 8.1+ band)", ">", 8.0),
            Cutoff("9.0% or above (US HEDIS 'poor control')", ">=", 9.0),
        ),
        sources=("ACE-DM", "HH"),
        note="Singapore guidelines give a target (7.0% or below), not an 'uncontrolled' cut-off.",
    ),
    # Same values as the skill, relabelled with Singapore's ACE categories.
    # Used to be labelled ">=140 (JNC7)" and ">=130 (2017 ACC/AHA)".
    LabThreshold(
        test="Systolic BP",
        names=("Systolic BP", "SBP", "Systolic blood pressure", "BP systolic"),
        unit="mmHg",
        terms=("uncontrolled hypertension", "uncontrolled blood pressure", "high blood pressure"),
        cutoffs=(
            Cutoff("140 or above (Grade 1 hypertension and above, Singapore ACE)", ">=", 140.0),
            Cutoff("130 or above (high-normal and above, Singapore ACE)", ">=", 130.0),
        ),
        sources=("ACE-HTN",),
    ),
    # Converted to mmol/L, the unit Singapore labs report, and the two ACE
    # targets added. Used to be (skill, US): >=190, >=160, >=100 mg/dL.
    # 1 mmol/L = 38.67 mg/dL: 190 = 4.9, 160 = 4.1, 100 = 2.6, 70 = 1.8.
    LabThreshold(
        test="LDL cholesterol",
        names=("LDL cholesterol", "LDL", "LDL-C", "LDL cholesterol (calculated)"),
        unit="mmol/L",
        terms=("high LDL", "high cholesterol", "uncontrolled cholesterol"),
        cutoffs=(
            Cutoff("4.9 or above (severe; was 190 mg/dL)", ">=", 4.9),
            Cutoff("4.1 or above (high; was 160 mg/dL)", ">=", 4.1),
            Cutoff("2.6 or above (above the ACE target for age 40 or under, or CKD)", ">=", 2.6),
            Cutoff("1.8 or above (above the ACE target for age over 40 or other risks)", ">=", 1.8),
        ),
        sources=("ACE-LIP",),
    ),
    # Asian cut-offs. Used to be (skill, WHO): overweight >=25, obese >=30,
    # class III >=40.
    LabThreshold(
        test="BMI",
        names=("BMI", "Body mass index"),
        unit="kg/m2",
        terms=("overweight", "obese", "obesity", "morbidly obese"),
        cutoffs=(
            Cutoff("23 or above (overweight and above, Asian cut-off)", ">=", 23.0),
            Cutoff("27.5 or above (obese, Asian cut-off)", ">=", 27.5),
            Cutoff("37.5 or above (morbidly obese, Asian cut-off)", ">=", 37.5),
        ),
        sources=("HPB-OB",),
    ),
    # Checked against Singapore's ACE guidance: same as KDIGO. No change.
    LabThreshold(
        test="eGFR",
        names=("eGFR", "Estimated GFR", "GFR"),
        unit="mL/min/1.73m2",
        terms=("reduced kidney function", "chronic kidney disease", "low eGFR", "CKD"),
        cutoffs=(
            Cutoff("Below 60 (CKD stage 3 and above)", "<", 60.0),
            Cutoff("Below 45 (CKD stage 3b and above)", "<", 45.0),
            Cutoff("Below 30 (CKD stage 4 and above)", "<", 30.0),
        ),
        sources=("ACE-CKD",),
    ),
)


def find_threshold(test_value: str) -> LabThreshold | None:
    """The registry entry for a lab test as the data spells it, or None if it has none."""
    wanted = test_value.strip().lower()
    for entry in LAB_THRESHOLDS:
        if any(wanted == n.lower() for n in entry.names):
            return entry
    return None


def describe() -> list[dict[str, Any]]:
    """The registry as plain data, for describe_data."""
    return [
        {
            "test": t.test,
            "unit": t.unit,
            "terms": list(t.terms),
            "cutoffs": [{"label": c.label, "op": c.op, "value": c.value} for c in t.cutoffs],
            "sources": list(t.sources),
            "note": t.note,
        }
        for t in LAB_THRESHOLDS
    ]
