# Singapore cut-offs for lab-value criteria

Offer these as options and let the user choose; never pick one yourself.
Match the user's words to a test with **Terms**, and the data's spelling to a
test with **Names** (case does not matter; confirm with `list_values`). The
value must be stored in the **Unit** shown.

Adapted from the clinical threshold registry in Databricks' open-source
cohort-builder skill (`vital-skills`), with each cut-off changed to Singapore
guidelines. **Was** gives the skill's original US/WHO value.

## HbA1c

- **Names:** HbA1c, Hb A1c, HBA1C, A1C, Glycated haemoglobin
- **Unit:** %
- **Terms:** uncontrolled diabetes, uncontrolled HbA1c, poorly controlled diabetes

| Option | keep_if | Source |
|---|---|---|
| Above 7.0% (above the Singapore ACE target) | `>` 7.0 | ACE-DM |
| Above 8.0% (common clinical "uncontrolled"; HealthHub 8.1+ band) | `>` 8.0 | HH |
| 9.0% or above (US HEDIS "poor control") | `>=` 9.0 | — |

Was: above 8.0% and 9.0% or above only. Singapore guidelines give a target
(7.0% or below), not an "uncontrolled" cut-off, so say so when offering these.

## Systolic BP

- **Names:** Systolic BP, SBP, Systolic blood pressure, BP systolic
- **Unit:** mmHg
- **Terms:** uncontrolled hypertension, uncontrolled blood pressure, high blood pressure

| Option | keep_if | Source |
|---|---|---|
| 140 or above (Grade 1 hypertension and above) | `>=` 140 | ACE-HTN |
| 130 or above (high-normal and above) | `>=` 130 | ACE-HTN |

Was: the same values, labelled JNC7 (140) and 2017 ACC/AHA (130).

## LDL cholesterol

- **Names:** LDL cholesterol, LDL, LDL-C
- **Unit:** mmol/L (Singapore labs; 1 mmol/L = 38.67 mg/dL)
- **Terms:** high LDL, high cholesterol, uncontrolled cholesterol

| Option | keep_if | Source |
|---|---|---|
| 4.9 or above (severe) | `>=` 4.9 | — |
| 4.1 or above (high) | `>=` 4.1 | — |
| 2.6 or above (above the target for age 40 or under, or CKD) | `>=` 2.6 | ACE-LIP |
| 1.8 or above (above the target for age over 40 or other risk factors) | `>=` 1.8 | ACE-LIP |

Was: 190, 160 and 100 mg/dL (4.9, 4.1 and 2.6 mmol/L); the 1.8 target is new.

## BMI

- **Names:** BMI, Body mass index
- **Unit:** kg/m²
- **Terms:** overweight, obese, obesity, morbidly obese

| Option | keep_if | Source |
|---|---|---|
| 23 or above (overweight and above, Asian cut-off) | `>=` 23 | HPB-OB |
| 27.5 or above (obese, Asian cut-off) | `>=` 27.5 | HPB-OB |
| 37.5 or above (morbidly obese, Asian cut-off) | `>=` 37.5 | HPB-OB |

Was (WHO): overweight 25, obese 30, class III 40.

## eGFR

- **Names:** eGFR, Estimated GFR, GFR
- **Unit:** mL/min/1.73m²
- **Terms:** reduced kidney function, chronic kidney disease, low eGFR, CKD

| Option | keep_if | Source |
|---|---|---|
| Below 60 (CKD stage 3 and above) | `<` 60 | ACE-CKD |
| Below 45 (CKD stage 3b and above) | `<` 45 | ACE-CKD |
| Below 30 (CKD stage 4 and above) | `<` 30 | ACE-CKD |

Was: the same (KDIGO); Singapore follows it.

## Sources

| Key | Guideline |
|---|---|
| ACE-DM | ACE Clinical Guidance, T2DM: personalising management (May 2023): target HbA1c 7.0% or below for most patients |
| HH | HealthHub Diabetes Hub treatment targets (Nov 2023): HbA1c bands 7.0 or below / 7.1–8.0 / 8.1 and above |
| ACE-HTN | ACE Clinical Guidance, Hypertension (Dec 2023): 130–139 high-normal, 140–159 Grade 1, 160–179 Grade 2, 180+ Grade 3 |
| ACE-LIP | ACE Clinical Guidance, Lipid management (Dec 2023): LDL-C below 1.8 mmol/L if age over 40 or other risk factors, below 2.6 if age 40 or under, or CKD |
| HPB-OB | HPB-MOH Clinical Practice Guidelines on Obesity 1/2016: Asian BMI bands 23–27.4 overweight, 27.5–32.4 obese, 32.5–37.4 severely obese, 37.5+ morbidly obese |
| ACE-CKD | ACE Clinical Guidance, CKD: early detection (Oct 2022): CKD if eGFR below 60 for 3 months or more |

HEALIX (real data): add the lab table's spelling of each test to **Names** and
check the units before using these cut-offs.
