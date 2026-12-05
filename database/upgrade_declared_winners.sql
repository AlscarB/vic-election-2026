-- =====================================================================
-- upgrade_declared_winners.sql
-- ONE-OFF upgrade for a database built with the OLD 01_schema.sql.
-- (A fresh install doesn't need this: 01_schema.sql already has it.)
--
-- What it does:
--   1. Adds IsElected and FinalTcpVotes to CANDIDATES
--   2. Replaces v_district_winner: declared winner first, 2CP lead only
--      for seats not yet declared (see 01_schema.sql for the full story)
--
-- Run it ONCE. A second run fails with "Duplicate column name" (harmless:
-- it means the upgrade is already done).
-- AFTERWARDS: re-run the scraper + loader (fills the new columns), then
-- re-run 02_queries.sql (v_seat_changes gains the winner source columns).
-- =====================================================================

USE vic_elections;

ALTER TABLE CANDIDATES
  ADD COLUMN IsElected     BOOLEAN NOT NULL DEFAULT FALSE AFTER PartyID,
  ADD COLUMN FinalTcpVotes INT     NULL                     AFTER IsElected,
  ADD CONSTRAINT chk_final_tcp CHECK (FinalTcpVotes IS NULL OR FinalTcpVotes >= 0);

-- ---------------------------------------------------------------------
-- v_district_winner
-- Who won each district, and by how much.
--
-- LESSON FROM THE REAL DATA: the booth-by-booth 2CP count is only an
-- EARLY INDICATOR. The official result is the full distribution of
-- preferences, and in very close seats the two can disagree. Pakenham
-- 2022: the 2CP count had the Liberal ahead by 90 votes; the distribution
-- of preferences elected Labor's Emma Vulin by 307. So:
--   * declared seat  -> the declared winner, with the official final margin
--   * not declared   -> the 2CP leader, marked 'Provisional (2CP lead)'
-- UNION ALL stacks the two groups into one result.
-- Margin = winner's 2CP % minus 50 (61.15% -> 11.15 points).
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_district_winner AS
-- Part 1: DECLARED seats. The official winner (IsElected) and, where the
-- VEC has published it, the official final 2CP from the distribution of
-- preferences. If not, fall back to the booth 2CP % for that candidate.
SELECT
  e.ElectionYear,
  d.DistrictID,
  d.DistrictName,
  c.FullName                            AS Winner,
  COALESCE(p.ShortName, 'IND')          AS Party,
  COALESCE(p.PartyGroup, 'Independent') AS PartyGroup,
  COALESCE(ROUND(100 * c.FinalTcpVotes / ft.FinalTotal, 2), t.VotePct)          AS TcpPct,
  ROUND(COALESCE(ROUND(100 * c.FinalTcpVotes / ft.FinalTotal, 2), t.VotePct) - 50, 2) AS Margin,
  'Declared'                            AS WinnerSource
FROM CANDIDATES c
JOIN ELECTIONS e     ON e.ElectionID = c.ElectionID
JOIN DISTRICTS d     ON d.DistrictID = c.DistrictID
LEFT JOIN PARTIES p  ON p.PartyID    = c.PartyID
LEFT JOIN v_district_tcp t ON t.CandidateID = c.CandidateID
LEFT JOIN (
  SELECT ElectionID, DistrictID, SUM(FinalTcpVotes) AS FinalTotal
  FROM CANDIDATES
  WHERE FinalTcpVotes IS NOT NULL
  GROUP BY ElectionID, DistrictID
) ft ON ft.ElectionID = c.ElectionID AND ft.DistrictID = c.DistrictID
WHERE c.IsElected = TRUE

UNION ALL

-- Part 2: NOT YET DECLARED. Whoever leads the booth 2CP count, labelled
-- provisional. NOT EXISTS skips any seat already covered by Part 1.
SELECT
  t.ElectionYear,
  t.DistrictID,
  t.DistrictName,
  t.FullName,
  t.Party,
  t.PartyGroup,
  t.VotePct,
  ROUND(t.VotePct - 50, 2),
  'Provisional (2CP lead)'
FROM v_district_tcp t
JOIN ELECTIONS e ON e.ElectionYear = t.ElectionYear
WHERE t.Votes = (
        SELECT MAX(t2.Votes) FROM v_district_tcp t2
        WHERE t2.ElectionYear = t.ElectionYear AND t2.DistrictID = t.DistrictID)
  AND NOT EXISTS (
        SELECT 1 FROM CANDIDATES c2
        WHERE c2.ElectionID = e.ElectionID AND c2.DistrictID = t.DistrictID
          AND c2.IsElected = TRUE);
