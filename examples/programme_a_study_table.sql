-- Example input for the study tools, on the synthetic Programme A data in workspace.cohort.
-- Not part of the server: the study tools read any one-row-per-patient table the user names.
-- Index date: enrolment date for members; 2022-01-01 for non-members (mid enrolment period).
-- Every covariate is measured before the index date; the outcome is in the 365 days after it.
CREATE OR REPLACE TABLE workspace.cohort.programme_a_study AS
WITH idx AS (
  SELECT p.patient_id, p.gender, p.ethnicity, p.date_of_birth,
         CASE WHEN m.patient_id IS NULL THEN 'Usual care' ELSE 'Programme A' END AS programme,
         COALESCE(m.enrollment_date, DATE'2022-01-01') AS index_date
  FROM workspace.cohort.master_patient p
  LEFT JOIN workspace.cohort.program_members m ON m.patient_id = p.patient_id
),
conds AS (
  SELECT patient_id,
         MAX(CASE WHEN condition_name = 'diabetes' THEN 1 ELSE 0 END) AS diabetes,
         MAX(CASE WHEN condition_name = 'copd' THEN 1 ELSE 0 END) AS copd,
         MAX(CASE WHEN condition_name = 'heart_failure' THEN 1 ELSE 0 END) AS heart_failure,
         MAX(CASE WHEN condition_name = 'ckd' THEN 1 ELSE 0 END) AS ckd
  FROM workspace.cohort.chronic_conditions GROUP BY patient_id
),
ed AS (
  SELECT i.patient_id,
         SUM(CASE WHEN e.attendance_date >= date_sub(i.index_date, 365)
                   AND e.attendance_date < i.index_date THEN 1 ELSE 0 END) AS ed_visits_prior_year,
         MAX(CASE WHEN e.attendance_date >= i.index_date
                   AND e.attendance_date < date_add(i.index_date, 365) THEN 1 ELSE 0 END) AS any_ed_12m
  FROM idx i LEFT JOIN workspace.cohort.ed_episodes e ON e.patient_id = i.patient_id
  GROUP BY i.patient_id
)
SELECT i.patient_id, i.programme, i.index_date,
       FLOOR(datediff(i.index_date, i.date_of_birth) / 365.25) AS age_at_index,
       i.gender, i.ethnicity,
       COALESCE(c.diabetes, 0) AS diabetes, COALESCE(c.copd, 0) AS copd,
       COALESCE(c.heart_failure, 0) AS heart_failure, COALESCE(c.ckd, 0) AS ckd,
       COALESCE(ed.ed_visits_prior_year, 0) AS ed_visits_prior_year,
       COALESCE(ed.any_ed_12m, 0) AS any_ed_12m
FROM idx i
LEFT JOIN conds c ON c.patient_id = i.patient_id
LEFT JOIN ed ON ed.patient_id = i.patient_id;
