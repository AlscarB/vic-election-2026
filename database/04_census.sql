-- =====================================================================
-- 04_census.sql
-- 2021 Census profile for each 2022 district, and how it relates to
-- the 2022 -> 2026 swings.
--
-- RUN ORDER: 01_schema.sql, loader, 02_queries.sql, 03_regions.sql,
--            then THIS file, then:  py census/build_census.py --load
-- Safe to re-run, but re-running empties CENSUS_DISTRICT (DROP TABLE),
-- so run the census --load step again afterwards.
--
-- The numbers come from census/build_census.py, which rebuilds the 2021
-- Census on the NEW district boundaries from ~15,000 small areas (SA1s).
-- See that file for how, and the README for how it was checked.
-- =====================================================================

USE vic_elections;

-- ---------------------------------------------------------------------
-- CENSUS_DISTRICT: one row per district, holding COUNTS (not %).
-- Same rule as DISTRICT_STATS: store raw counts, work out percentages in
-- a view, so a percentage can never disagree with the numbers behind it.
-- DECIMAL(10,1): counts can have a decimal part, because a small area
-- straddling a boundary is split by share (e.g. 0.8 x 412 people).
-- ---------------------------------------------------------------------
DROP VIEW IF EXISTS v_census_swing_correlation;
DROP VIEW IF EXISTS v_census_long;
DROP VIEW IF EXISTS v_census_profile;
DROP TABLE IF EXISTS CENSUS_DISTRICT;

CREATE TABLE CENSUS_DISTRICT (
  DistrictID        INT            NOT NULL,
  Population        DECIMAL(10,1)  NOT NULL,
  Age20to34         DECIMAL(10,1)  NOT NULL,
  Age65Plus         DECIMAL(10,1)  NOT NULL,
  Age15Plus         DECIMAL(10,1)  NOT NULL,
  BornOverseas      DECIMAL(10,1)  NOT NULL,
  BirthplaceStated  DECIMAL(10,1)  NOT NULL,   -- answered the birthplace question
  OtherLanguage     DECIMAL(10,1)  NOT NULL,   -- speak a language other than English at home
  LanguageStated    DECIMAL(10,1)  NOT NULL,
  DegreeHolders     DECIMAL(10,1)  NOT NULL,   -- bachelor degree or higher
  NoReligion        DECIMAL(10,1)  NOT NULL,
  ReligionTotal     DECIMAL(10,1)  NOT NULL,
  ReligionNotStated DECIMAL(10,1)  NOT NULL,   -- religion is an optional question
  Dwellings         DECIMAL(10,1)  NOT NULL,   -- occupied private dwellings
  OwnedOutright     DECIMAL(10,1)  NOT NULL,
  OwnedMortgage     DECIMAL(10,1)  NOT NULL,
  Renting           DECIMAL(10,1)  NOT NULL,
  Households        DECIMAL(10,1)  NOT NULL,
  IncomeNotStated   DECIMAL(10,1)  NOT NULL,   -- partly or fully not stated
  LowIncomeHh       DECIMAL(10,1)  NOT NULL,   -- under $650 a week
  HighIncomeHh      DECIMAL(10,1)  NOT NULL,   -- $3,000+ a week
  LabourForce       DECIMAL(10,1)  NOT NULL,
  Unemployed        DECIMAL(10,1)  NOT NULL,
  MedianAge         DECIMAL(5,1)   NULL,       -- rebuilt from single-year age counts
  MedianHhdIncome   DECIMAL(8,1)   NULL,       -- weekly $, rebuilt from income bands
  SplitSharePct     DECIMAL(4,1)   NOT NULL,   -- % of people from small areas split across a boundary
  PRIMARY KEY (DistrictID),
  CONSTRAINT chk_census_counts CHECK (Population >= 0 AND Dwellings >= 0 AND Households >= 0),
  CONSTRAINT chk_census_split  CHECK (SplitSharePct BETWEEN 0 AND 100),
  -- CASCADE: a census row is just extra detail about its district.
  CONSTRAINT fk_census_district FOREIGN KEY (DistrictID)
    REFERENCES DISTRICTS (DistrictID) ON DELETE CASCADE
) ENGINE=InnoDB;


-- ---------------------------------------------------------------------
-- v_census_profile: the counts turned into the percentages people use.
-- Each % has the RIGHT bottom number ("denominator"):
--   % with a degree   / people aged 15+ (not everyone, babies can't have one)
--   % born overseas   / people who answered the birthplace question
--   % no religion     / people who answered the (optional) religion question
--   % low/high income / households that stated their full income
--   unemployment rate / people in the labour force (working or looking)
-- NULLIF(x, 0) avoids a divide-by-zero error.
-- ---------------------------------------------------------------------
CREATE VIEW v_census_profile AS
SELECT
  d.DistrictID,
  d.DistrictName,
  d.RegionName,
  ROUND(c.Population)                                                    AS Population,
  c.MedianAge,
  c.MedianHhdIncome,
  ROUND(100 * c.Age20to34     / NULLIF(c.Population, 0), 1)              AS PctAge20to34,
  ROUND(100 * c.Age65Plus     / NULLIF(c.Population, 0), 1)              AS PctAge65Plus,
  ROUND(100 * c.BornOverseas  / NULLIF(c.BirthplaceStated, 0), 1)        AS PctBornOverseas,
  ROUND(100 * c.OtherLanguage / NULLIF(c.LanguageStated, 0), 1)          AS PctOtherLanguage,
  ROUND(100 * c.DegreeHolders / NULLIF(c.Age15Plus, 0), 1)               AS PctDegree,
  ROUND(100 * c.NoReligion    / NULLIF(c.ReligionTotal - c.ReligionNotStated, 0), 1) AS PctNoReligion,
  ROUND(100 * c.Renting       / NULLIF(c.Dwellings, 0), 1)               AS PctRenting,
  ROUND(100 * c.OwnedOutright / NULLIF(c.Dwellings, 0), 1)               AS PctOwnedOutright,
  ROUND(100 * c.OwnedMortgage / NULLIF(c.Dwellings, 0), 1)               AS PctMortgage,
  ROUND(100 * c.LowIncomeHh   / NULLIF(c.Households - c.IncomeNotStated, 0), 1)  AS PctLowIncome,
  ROUND(100 * c.HighIncomeHh  / NULLIF(c.Households - c.IncomeNotStated, 0), 1)  AS PctHighIncome,
  ROUND(100 * c.Unemployed    / NULLIF(c.LabourForce, 0), 1)             AS UnemploymentRate,
  c.SplitSharePct
FROM CENSUS_DISTRICT c
JOIN DISTRICTS d ON d.DistrictID = c.DistrictID;


-- ---------------------------------------------------------------------
-- v_census_long: the same profile, one row per district per MEASURE.
-- "Wide" (one column per measure) is nice to read; "long" (a Measure
-- column + a Value column) lets ONE query handle every measure at once,
-- e.g. the correlation view below. UNION ALL stacks the SELECTs on top
-- of each other (ALL = keep every row, don't waste time removing duplicates).
-- ---------------------------------------------------------------------
CREATE VIEW v_census_long AS
          SELECT DistrictID, 'Median age'                    AS Measure, MedianAge        AS Value FROM v_census_profile
UNION ALL SELECT DistrictID, 'Median household income ($/wk)',          MedianHhdIncome           FROM v_census_profile
UNION ALL SELECT DistrictID, '% aged 20-34',                            PctAge20to34              FROM v_census_profile
UNION ALL SELECT DistrictID, '% aged 65+',                              PctAge65Plus              FROM v_census_profile
UNION ALL SELECT DistrictID, '% born overseas',                         PctBornOverseas           FROM v_census_profile
UNION ALL SELECT DistrictID, '% other language at home',                PctOtherLanguage          FROM v_census_profile
UNION ALL SELECT DistrictID, '% bachelor degree or higher',             PctDegree                 FROM v_census_profile
UNION ALL SELECT DistrictID, '% no religion',                           PctNoReligion             FROM v_census_profile
UNION ALL SELECT DistrictID, '% renting',                               PctRenting                FROM v_census_profile
UNION ALL SELECT DistrictID, '% owned outright',                        PctOwnedOutright          FROM v_census_profile
UNION ALL SELECT DistrictID, '% with a mortgage',                       PctMortgage               FROM v_census_profile
UNION ALL SELECT DistrictID, '% low-income households',                 PctLowIncome              FROM v_census_profile
UNION ALL SELECT DistrictID, '% high-income households',                PctHighIncome             FROM v_census_profile
UNION ALL SELECT DistrictID, 'Unemployment rate (%)',                   UnemploymentRate          FROM v_census_profile;


-- ---------------------------------------------------------------------
-- v_census_swing_correlation
-- For every Census measure x every party group: how strongly do they
-- move together across the districts? (Pearson correlation, r)
--   r = +1   perfectly together (more X -> bigger swing to the party)
--   r =  0   no straight-line relationship
--   r = -1   perfectly opposite
--   Rough guide: |r| < 0.3 weak, 0.3-0.6 moderate, > 0.6 strong.
--
-- MySQL has no CORR() function, so this is the textbook formula written
-- out with SUMs:
--            n*Sxy - Sx*Sy
--   r = -------------------------------------
--       SQRT( (n*Sxx - Sx^2) * (n*Syy - Sy^2) )
-- where n = number of districts, Sx = SUM(x), Sxy = SUM(x*y), etc.
--
-- Outcome 'Swing'    = primary vote swing 2022 -> 2026 (districts with both years)
-- Outcome 'Vote 2026' = 2026 primary vote %, seats the group contested
--
-- CAUTION (say this in interviews): this is about AREAS, not people.
-- "Seats with more renters swung to X" does NOT mean renters voted X.
-- Assuming it does is called the ecological fallacy.
-- ---------------------------------------------------------------------
CREATE VIEW v_census_swing_correlation AS
SELECT
  pairs.Measure,
  pairs.PartyGroup,
  pairs.Outcome,
  COUNT(*) AS Districts,
  ROUND(
    (COUNT(*) * SUM(pairs.x * pairs.y) - SUM(pairs.x) * SUM(pairs.y))
    / NULLIF(SQRT( (COUNT(*) * SUM(pairs.x * pairs.x) - SUM(pairs.x) * SUM(pairs.x))
                 * (COUNT(*) * SUM(pairs.y * pairs.y) - SUM(pairs.y) * SUM(pairs.y)) ), 0)
  , 3) AS r
FROM (
  -- Every (district, measure, party group) with x = Census value, y = outcome.
  SELECT cl.Measure, s.PartyGroup, 'Swing' AS Outcome, cl.Value AS x, s.Swing AS y
  FROM v_census_long cl
  JOIN v_primary_swing s ON s.DistrictID = cl.DistrictID
  WHERE cl.Value IS NOT NULL
  UNION ALL
  SELECT cl.Measure, s.PartyGroup, 'Vote 2026', cl.Value, s.Pct2026
  FROM v_census_long cl
  JOIN v_primary_swing s ON s.DistrictID = cl.DistrictID
  WHERE cl.Value IS NOT NULL AND s.Pct2026 IS NOT NULL
) pairs
GROUP BY pairs.Measure, pairs.PartyGroup, pairs.Outcome;


-- =====================================================================
-- EXAMPLE QUERIES (run one at a time)
-- =====================================================================

-- A. The Census profile of one district.
SELECT * FROM v_census_profile WHERE DistrictName = 'Point Cook';

-- B. Which Census measures go with the swing to One Nation, strongest first?
--    ABS() sorts by strength, whichever direction.
SELECT Measure, Districts, r
FROM v_census_swing_correlation
WHERE PartyGroup = 'One Nation' AND Outcome = 'Swing'
ORDER BY ABS(r) DESC;

-- C. The strongest relationship for each party group (any measure).
--    The subquery finds each group's biggest |r|; the outer query keeps that row.
SELECT c.PartyGroup, c.Measure, c.r
FROM v_census_swing_correlation c
WHERE c.Outcome = 'Swing'
  AND ABS(c.r) = (SELECT MAX(ABS(c2.r)) FROM v_census_swing_correlation c2
                  WHERE c2.PartyGroup = c.PartyGroup AND c2.Outcome = 'Swing')
ORDER BY ABS(c.r) DESC;

-- D. Seats that changed hands, with a few Census facts beside them.
SELECT s.DistrictName, s.Group2022, s.Group2026,
       p.MedianHhdIncome, p.PctDegree, p.PctBornOverseas, p.PctRenting
FROM v_seat_changes s
JOIN v_census_profile p ON p.DistrictID = s.DistrictID
WHERE s.Status = 'Changed hands'
ORDER BY p.MedianHhdIncome;
