"""The study step: the rwe-cohortstudy workflow (Vital Skills) as plain functions.

Workflow (rwe-cohortstudy steps)            Here
  1 study question (PICO)                    validate(): question, population, intervention,
                                             comparator, outcome, follow_up are all required
  2-3 cohort and baseline covariates          the user's cohort table; the user confirms every
                                             covariate was measured before time zero
  4 propensity score                         propensity(): logistic regression, AUC
  5 confounding adjustment                   the user's choice of method:
                                             match(): 1:1 nearest neighbour on logit(PS), no
                                             replacement, caliper chosen by the user; or
                                             ipw_weights(): inverse probability weighting, ATE
                                             (stabilized) or ATT, as in rwe-cohortstudy 4.1-4.2
  6 balance diagnostics                      smd_table(): SMD per covariate, balanced if all < 0.1
  7 effect estimation                        effect(): binary -> OR (logistic, HC1), RR (modified
                                             Poisson, HC1), RD; continuous -> mean difference (HC1)
  8 sensitivity analysis                     evalue()
  9 reporting                                analyse() returns sizes at every stage, Table 1 before
                                             and after matching, the balance table and the PS model

Guardrails, enforced in code rather than left to the agent:
  G1 baseline covariates only        no run unless the user confirmed every covariate is pre-treatment
  G2 common support                  patients outside it are counted, reported and trimmed
  G3 balance before effect           effect() refuses while any SMD >= 0.1
  G4 no unadjusted causal claims     crude rates are labelled descriptive only
  G5 95% CI on every estimate        robust (HC1) standard errors
  G6 sensitivity with every effect   an E-value is always returned with the estimate
  G7 PH test for Cox                 time-to-event is refused in this version (no Cox model yet)

Nothing here knows the data: the table and every column come from the study definition.
"""

from __future__ import annotations

import hashlib
import json
import math
import warnings
from typing import Any

import numpy as np
import pandas as pd

SMD_LIMIT = 0.1
MIN_PER_GROUP = 10
MAX_ROWS = 200_000
PICO = ("question", "population", "intervention", "comparator", "outcome", "follow_up")
OUTCOME_TYPES = ("binary", "continuous")
METHODS = ("matching", "ipw")
ESTIMANDS = ("ATE", "ATT")


class StudyError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


# ---------------------------------------------------------------- definition


def problems(study: Any) -> list[str]:
    """What is missing or wrong in a study definition (empty if it is complete)."""
    if not isinstance(study, dict):
        return ["study must be an object."]
    out: list[str] = []
    design = study.get("design")
    if not isinstance(design, dict):
        out.append("design is required: " + ", ".join(PICO) + " (rwe-cohortstudy step 1).")
    else:
        missing = [k for k in PICO if not str(design.get(k) or "").strip()]
        if missing:
            out.append(f"design is missing {missing}. Ask the user; do not fill these in yourself.")
    for key in ("cohort_table", "patient_id"):
        if not isinstance(study.get(key), str) or not study.get(key):
            out.append(f"{key} is required.")
    t = study.get("treatment")
    if not isinstance(t, dict) or not t.get("column") or "treated_value" not in t:
        out.append("treatment needs {column, treated_value}: which value means the intervention group.")
    o = study.get("outcome")
    if not isinstance(o, dict) or not o.get("column"):
        out.append("outcome needs {column, type}.")
    elif o.get("type") == "time_to_event":
        out.append("Time-to-event outcomes need a Cox model with a proportional-hazards test "
                   "(guardrail 7); this version does not have it. Use a binary or continuous outcome.")
    elif o.get("type") not in OUTCOME_TYPES:
        out.append(f"outcome.type must be one of {list(OUTCOME_TYPES)}.")
    covs = study.get("covariates")
    if not isinstance(covs, list) or not covs or not all(isinstance(c, str) and c for c in covs):
        out.append("covariates must be a non-empty list of column names (the baseline confounders).")
    if study.get("covariates_before_time_zero") is not True:
        out.append("The user must confirm every covariate was measured before time zero "
                   "(covariates_before_time_zero: true). Post-treatment variables must never go "
                   "into the propensity model (guardrail 1). Ask; do not assume.")
    method = study.get("method")
    if method not in METHODS:
        out.append("method is the user's choice: 'matching' (1:1 on the propensity score, drops "
                   "unmatched patients) or 'ipw' (weights every patient; often balances small "
                   "groups better). Ask; do not choose it.")
    if method == "matching":
        cal = study.get("caliper")
        if not isinstance(cal, (int, float)) or isinstance(cal, bool) or not 0 < cal <= 1:
            out.append("caliper is the user's choice: maximum match distance in SD of logit(PS), "
                       "between 0 and 1 (0.1-0.2 is typical). Ask; do not choose it.")
    if method == "ipw" and study.get("estimand") not in ESTIMANDS:
        out.append("estimand is the user's choice: 'ATE' (effect if everyone were treated vs no one) "
                   "or 'ATT' (effect in the kind of patients who joined). Ask; do not choose it.")
    if isinstance(o, dict) and isinstance(covs, list):
        cols = [study.get("patient_id"), (t or {}).get("column") if isinstance(t, dict) else None,
                o.get("column")]
        if any(c in covs for c in cols if c):
            out.append("The patient id, treatment and outcome columns cannot be covariates.")
    return out


def validate(study: Any) -> None:
    p = problems(study)
    if p:
        raise StudyError(p)


def code(study: dict) -> str:
    """Confirmation code for this exact study definition."""
    return hashlib.sha256(json.dumps(study, sort_keys=True, default=str).encode()).hexdigest()[:10]


def columns(study: dict) -> list[str]:
    return [study["patient_id"], study["treatment"]["column"], study["outcome"]["column"],
            *study["covariates"]]


def describe(study: dict) -> dict[str, Any]:
    d, t, o = study["design"], study["treatment"], study["outcome"]
    return {
        **{k: d[k] for k in PICO},
        "data": (f"{study['cohort_table']}: one row per {study['patient_id']}; intervention group = "
                 f"{t['column']} is {t['treated_value']!r}, everyone else is the comparator; outcome "
                 f"= {o['column']} ({o['type']})."),
        "baseline_covariates": study["covariates"],
        "method": (f"Propensity score by logistic regression on the covariates; patients outside "
                   f"common support trimmed; {_adjustment(study)}; balance required (every SMD < "
                   f"{SMD_LIMIT}) before any effect; "
                   + ("odds ratio, risk ratio and risk difference" if o["type"] == "binary"
                      else "mean difference")
                   + " with 95% CI (robust SE), and an E-value."),
    }


def choices(study: dict) -> list[str]:
    return [
        f"Intervention group: {study['treatment']['column']} = {study['treatment']['treated_value']!r}",
        f"Outcome: {study['outcome']['column']}, analysed as {study['outcome']['type']}",
        f"Baseline covariates (all measured before time zero): {study['covariates']}",
        (f"Method: 1:1 matching, caliper {study['caliper']} SD of logit(PS)" if study["method"] == "matching"
         else f"Method: inverse probability weighting, estimand {study['estimand']}"),
    ]


def _adjustment(study: dict) -> str:
    if study["method"] == "matching":
        return (f"1:1 nearest-neighbour matching on logit(PS) without replacement, caliper "
                f"{study['caliper']} SD")
    return ("inverse probability weighting, "
            + ("stabilized ATE weights" if study["estimand"] == "ATE" else "ATT weights"))


# ---------------------------------------------------------------- data


def frame(cols: list[str], rows: Any, study: dict) -> tuple[pd.DataFrame, dict[str, int]]:
    """The analysis table: treated flag, outcome, covariates; rows with a missing value dropped
    and counted (a missing value is never filled in)."""
    df = pd.DataFrame([list(r) for r in rows], columns=cols)
    pid, tcol, ocol = study["patient_id"], study["treatment"]["column"], study["outcome"]["column"]
    n_all = len(df)
    if df[pid].duplicated().any():
        raise StudyError([f"{study['cohort_table']} has more than one row per {pid}."])
    complete = df.dropna(subset=columns(study))
    sizes = {"cohort": n_all, "missing_values_excluded": n_all - len(complete)}
    df = complete.copy()
    df["_t"] = (df[tcol].astype(str) == str(study["treatment"]["treated_value"])).astype(int)
    try:
        y = df[ocol].astype(float)
    except (TypeError, ValueError):
        y = pd.Series(np.nan, index=df.index)
    if y.isna().any():
        raise StudyError([f"Outcome column {ocol} is not numeric."])
    if study["outcome"]["type"] == "binary" and not set(y.unique()) <= {0, 1}:
        raise StudyError([f"Outcome column {ocol} is not 0/1, so it cannot be analysed as binary."])
    df["_y"] = y.astype(float)
    df = df.sort_values(pid, kind="mergesort").reset_index(drop=True)
    sizes["analysed"] = len(df)
    sizes["intervention"] = int(df["_t"].sum())
    sizes["comparator"] = int(len(df) - df["_t"].sum())
    return df, sizes


def design_matrix(df: pd.DataFrame, covariates: list[str]) -> pd.DataFrame:
    """Numeric covariates as they are; text and true/false covariates as 0/1 per level."""
    parts = []
    for c in covariates:
        s = df[c]
        # The warehouse returns some numbers as Decimal (object dtype): numbers stay numbers,
        # only text is split into levels.
        if not s.map(lambda v: isinstance(v, str)).any():
            parts.append(s.astype(float).rename(c))
        else:
            dummies = pd.get_dummies(s.astype(str), prefix=c, prefix_sep="=", dtype=float)
            parts.append(dummies)
    x = pd.concat(parts, axis=1)
    return x.loc[:, x.std(ddof=0) > 0]


def _drop_one_level(x: pd.DataFrame, covariates: list[str]) -> pd.DataFrame:
    """For a regression: leave out one level of each categorical covariate."""
    keep = list(x.columns)
    for c in covariates:
        levels = [k for k in keep if k.startswith(f"{c}=")]
        if len(levels) > 1:
            keep.remove(levels[0])
    return x[keep]


# ---------------------------------------------------------------- method


def propensity(df: pd.DataFrame, x: pd.DataFrame, covariates: list[str]) -> tuple[np.ndarray, float]:
    import statsmodels.api as sm

    xr = sm.add_constant(_drop_one_level(x, covariates), has_constant="add")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            fit = sm.GLM(df["_t"].to_numpy(), xr.to_numpy(), family=sm.families.Binomial()).fit()
        except Exception as e:
            raise StudyError(["The propensity model could not be fitted (often one covariate "
                              f"separates the groups completely): {type(e).__name__}."]) from e
    ps = np.clip(np.asarray(fit.predict(xr.to_numpy())), 1e-6, 1 - 1e-6)
    return ps, auc(df["_t"].to_numpy(), ps)


def auc(t: np.ndarray, score: np.ndarray) -> float:
    ranks = pd.Series(score).rank().to_numpy()
    n1 = int(t.sum())
    n0 = len(t) - n1
    if n1 == 0 or n0 == 0:
        return float("nan")
    return float((ranks[t == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def common_support(t: np.ndarray, ps: np.ndarray) -> tuple[float, float, np.ndarray]:
    lo = max(ps[t == 1].min(), ps[t == 0].min())
    hi = min(ps[t == 1].max(), ps[t == 0].max())
    return float(lo), float(hi), (ps >= lo) & (ps <= hi)


def match(df: pd.DataFrame, caliper: float) -> pd.DataFrame:
    """1:1 nearest neighbour on logit(PS), no replacement, caliper in SD of the treated logit(PS).
    Treated patients are taken in patient-id order, so the same data gives the same matches."""
    logit = np.log(df["_ps"] / (1 - df["_ps"]))
    treated = df.index[df["_t"] == 1]
    width = caliper * float(np.std(logit[treated]))
    controls = {i: logit[i] for i in df.index[df["_t"] == 0]}
    pairs = []
    for i in treated:
        if not controls:
            break
        best = min(controls, key=lambda j: (abs(controls[j] - logit[i]), j))
        if abs(controls[best] - logit[i]) <= width:
            pairs.append((i, best))
            del controls[best]
    out = df.loc[[p for pair in pairs for p in pair]].copy()
    out["_pair"] = [k for k in range(len(pairs)) for _ in (0, 1)]
    return out


def smd(x: pd.Series, t: pd.Series, w: pd.Series | None = None) -> float:
    """SMD as in rwe-cohortstudy 5.1 (weighted when w is given)."""
    a, b = x[t == 1], x[t == 0]
    if len(a) < 2 or len(b) < 2:
        return float("nan")
    wa = np.ones(len(a)) if w is None else w[t == 1].to_numpy()
    wb = np.ones(len(b)) if w is None else w[t == 0].to_numpy()
    pa, pb = np.average(a, weights=wa), np.average(b, weights=wb)
    if set(x.unique()) <= {0.0, 1.0}:
        v = (pa * (1 - pa) + pb * (1 - pb)) / 2
    elif w is None:
        v = (a.var() + b.var()) / 2
    else:
        v = (np.average((a - pa) ** 2, weights=wa) + np.average((b - pb) ** 2, weights=wb)) / 2
    return float((pa - pb) / math.sqrt(v)) if v > 0 else 0.0


def ipw_weights(t: np.ndarray, ps: np.ndarray, estimand: str) -> np.ndarray:
    """rwe-cohortstudy 4.1-4.2: stabilized ATE weights, or ATT weights."""
    if estimand == "ATT":
        return np.where(t == 1, 1.0, ps / (1 - ps))
    p = t.mean()
    return np.where(t == 1, p / ps, (1 - p) / (1 - ps))


def ess(w: np.ndarray) -> float:
    """Effective sample size of a weighted group (Kish)."""
    return float(w.sum() ** 2 / (w ** 2).sum()) if len(w) else 0.0


def smd_table(x_all: pd.DataFrame, t_all: pd.Series, x_m: pd.DataFrame, t_m: pd.Series,
              w_m: pd.Series | None = None) -> list[dict]:
    rows = []
    for c in x_all.columns:
        after = smd(x_m[c], t_m, w_m)
        rows.append({"covariate": c, "smd_before": round(smd(x_all[c], t_all), 3),
                     "smd_after": round(after, 3),
                     "balanced": bool(not math.isnan(after) and abs(after) < SMD_LIMIT)})
    return rows


def table_one(x: pd.DataFrame, t: pd.Series, w: pd.Series | None = None) -> list[dict]:
    """Mean (SD) or % per group; weighted means and SDs when w is given."""
    rows = []
    w = pd.Series(1.0, index=x.index) if w is None else w

    def stat(v: pd.Series, wt: pd.Series) -> tuple[float, float]:
        mu = float(np.average(v, weights=wt))
        return mu, float(np.sqrt(np.average((v - mu) ** 2, weights=wt)))

    for c in x.columns:
        (ma, sa), (mb, sb) = stat(x[c][t == 1], w[t == 1]), stat(x[c][t == 0], w[t == 0])
        if set(x[c].unique()) <= {0.0, 1.0}:
            rows.append({"covariate": c, "intervention": f"{ma:.1%}", "comparator": f"{mb:.1%}"})
        else:
            rows.append({"covariate": c, "intervention": f"{ma:.2f} ({sa:.2f})",
                         "comparator": f"{mb:.2f} ({sb:.2f})"})
    return rows


def evalue(rr: float, lo: float, hi: float) -> dict[str, float]:
    """VanderWeele & Ding (2017), as in rwe-cohortstudy 8.1."""
    pt = rr if rr >= 1 else 1 / rr
    e = pt + math.sqrt(pt * (pt - 1))
    if lo <= 1 <= hi:
        e_ci = 1.0
    else:
        b = lo if rr >= 1 else 1 / hi
        e_ci = b + math.sqrt(b * (b - 1))
    return {"evalue_point": round(e, 3), "evalue_ci": round(e_ci, 3)}


def effect(m: pd.DataFrame, x_m: pd.DataFrame, covariates: list[str], outcome_type: str) -> dict:
    """Outcome model on the matched or weighted sample (weights in m._w; 1 when matched),
    adjusted for the covariates (doubly robust), robust HC1 standard errors."""
    import statsmodels.api as sm

    xr = sm.add_constant(_drop_one_level(x_m, covariates), has_constant="add")
    xr.insert(1, "_t", m["_t"].to_numpy())
    y = m["_y"].to_numpy()
    w = m["_w"].to_numpy() if "_w" in m else np.ones(len(m))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if outcome_type == "continuous":
            fit = sm.WLS(y, xr, weights=w).fit(cov_type="HC1")
            b, (lo, hi), p = fit.params["_t"], fit.conf_int().loc["_t"], fit.pvalues["_t"]
            sd = float(np.sqrt((m.loc[m._t == 1, "_y"].var() + m.loc[m._t == 0, "_y"].var()) / 2))
            # E-value for a continuous outcome: RR ~ exp(0.91 * d) (VanderWeele & Ding 2017)
            def to_rr(v: float) -> float:
                return math.exp(0.91 * v / sd) if sd > 0 else 1.0
            return {"mean_difference": _ci(b, lo, hi), "p_value": round(float(p), 4),
                    "sensitivity": evalue(to_rr(b), *sorted((to_rr(lo), to_rr(hi))))}
        try:
            logit = sm.GLM(y, xr, family=sm.families.Binomial(), freq_weights=w).fit(cov_type="HC1")
            pois = sm.GLM(y, xr, family=sm.families.Poisson(), freq_weights=w).fit(cov_type="HC1")
        except Exception as e:
            raise StudyError([f"The outcome model could not be fitted: {type(e).__name__}."]) from e
    or_ci = logit.conf_int().loc["_t"]
    rr_ci = pois.conf_int().loc["_t"]
    rr, rr_lo, rr_hi = (math.exp(v) for v in (pois.params["_t"], *rr_ci))
    p1 = float(np.average(logit.predict(xr.assign(_t=1)), weights=w))
    p0 = float(np.average(logit.predict(xr.assign(_t=0)), weights=w))
    return {
        "odds_ratio": _ci(math.exp(logit.params["_t"]), math.exp(or_ci[0]), math.exp(or_ci[1])),
        "risk_ratio": _ci(rr, rr_lo, rr_hi),
        "risk_difference": round(p1 - p0, 4),
        "p_value": round(float(pois.pvalues["_t"]), 4),
        "sensitivity": evalue(rr, rr_lo, rr_hi),
    }


def _ci(v: float, lo: float, hi: float) -> dict[str, float]:
    return {"estimate": round(float(v), 3), "ci95": [round(float(lo), 3), round(float(hi), 3)]}


def analyse(df: pd.DataFrame, sizes: dict[str, int], study: dict) -> dict[str, Any]:
    """Steps 4-6 (and the reporting of them). Deterministic: the same data and definition give
    the same propensity scores, matches and balance."""
    covs = study["covariates"]
    if sizes["intervention"] < MIN_PER_GROUP or sizes["comparator"] < MIN_PER_GROUP:
        raise StudyError([f"Too few patients to compare: {sizes['intervention']} in the intervention "
                          f"group, {sizes['comparator']} in the comparator (need {MIN_PER_GROUP} each)."])
    x = design_matrix(df, covs)
    ps, roc = propensity(df, x, covs)
    df = df.assign(_ps=ps)
    lo, hi, inside = common_support(df["_t"].to_numpy(), ps)
    trimmed = df[inside]
    if study["method"] == "matching":
        m = match(trimmed, study["caliper"]).assign(_w=1.0)
        adjusted = {"stage": "Matched 1:1", "patients": len(m), "pairs": len(m) // 2,
                    "unmatched_intervention": int(trimmed["_t"].sum()) - len(m) // 2}
        enough = len(m) >= 2 * MIN_PER_GROUP
    else:
        t = trimmed["_t"].to_numpy()
        w = ipw_weights(t, trimmed["_ps"].to_numpy(), study["estimand"])
        m = trimmed.assign(_w=w)
        e1, e0 = ess(w[t == 1]), ess(w[t == 0])
        adjusted = {"stage": f"Weighted (IPW, {study['estimand']})", "patients": len(m),
                    "effective_sample_size": {"intervention": round(e1, 1), "comparator": round(e0, 1)},
                    "largest_weight": round(float(w.max()), 2)}
        enough = min(e1, e0) >= MIN_PER_GROUP
    x_m = x.loc[m.index]
    balance = smd_table(x, df["_t"], x_m, m["_t"], m["_w"] if study["method"] == "ipw" else None)
    unbalanced = [r["covariate"] for r in balance if not r["balanced"]]
    stages = [
        {"stage": "Cohort table", "patients": sizes["cohort"]},
        {"stage": "Excluded: a missing value in treatment, outcome or a covariate",
         "patients": sizes["cohort"] - sizes["missing_values_excluded"],
         "removed": sizes["missing_values_excluded"]},
        {"stage": "Inside common support of the propensity score", "patients": int(inside.sum()),
         "removed": int((~inside).sum())},
        adjusted,
    ]
    return {
        "m": m, "x_m": x_m,
        "report": {
            "stages": stages,
            "propensity_model": {"method": "logistic regression", "covariates": list(x.columns),
                                 "auc": round(roc, 3),
                                 "common_support": [round(lo, 4), round(hi, 4)],
                                 "outside_common_support": int((~inside).sum())},
            "table_one_before": table_one(x, df["_t"]),
            "table_one_after": table_one(x_m, m["_t"], m["_w"]),
            "balance": balance,
            "balanced": not unbalanced and enough,
            "unbalanced_covariates": unbalanced,
            "descriptive_only_unadjusted": {
                "intervention_mean_outcome": round(float(df.loc[df._t == 1, "_y"].mean()), 4),
                "comparator_mean_outcome": round(float(df.loc[df._t == 0, "_y"].mean()), 4),
                "note": "Unadjusted and confounded: not a treatment effect (guardrail 4).",
            },
        },
    }
