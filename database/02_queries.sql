-- =====================================================================
-- 02_queries.sql
-- Analysis views and queries: swings, seats that changed hands,
-- booth-level results, how people voted, turnout.
--
-- RUN AFTER 01_schema.sql AND the loader. Safe to re-run any time:
-- CREATE OR REPLACE VIEW just swaps the old view definition for the new one.
--
-- HOW THIS FILE IS LAID OUT
--   Part A: VIEWS. Saved queries the dashboard will read from.
--           Each one builds on the ones before it, like building blocks.
--   Part B: EXAMPLE QUERIES. Questions you'd actually ask, answered by
--           SELECTing from the views. Run these one at a time
--           (cursor on the query, Ctrl+Enter in Workbench).
--
-- KEY TERMS
--   Primary vote / first preference: the '1' votes, before preferences.
--   2CP (two-candidate-preferred): after preferences are distributed,
--       how the votes split between the final two candidates.
--   Swing: change in a party's vote % between elections.
--       +5.00 = the party's vote went UP 5 percentage points.
--   Party group: Labor, Coalition (Liberal + Nationals), Greens,
--       One Nation, Independent, Other.
--
-- YEAR NUMBERS: the pivot views compare 2022 with 2026 and say so by
-- name (e.g. Pct2022). Loading a different pair of elections later
-- would mean changing those numbers.
-- =====================================================================

USE vic_elections;


-- #####################################################################
-- PART A: VIEWS
-- #####################################################################

-- ---------------------------------------------------------------------
-- A1. v_district_formal
-- Total formal (valid) votes per district per election, worked out by
-- adding up every candidate's first preference votes at every centre.
-- Lots of later views divide by this to get percentages.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_district_formal AS
SELECT
  c.ElectionID,
  e.ElectionYear,
  c.DistrictID,
  SUM(pv.Votes) AS FormalVotes
FROM PRIMARY_VOTES pv
JOIN CANDIDATES c ON c.CandidateID = pv.CandidateID
JOIN ELECTIONS e  ON e.ElectionID  = c.ElectionID
GROUP BY c.ElectionID, e.ElectionYear, c.DistrictID;


-- ---------------------------------------------------------------------
-- A2. v_group_primary
-- Primary vote per PARTY GROUP per district.
-- Different from v_district_primary (in 01_schema.sql), which is per
-- CANDIDATE: if two independents run in one seat, this view adds them
-- together as 'Independent'. Comparing groups (not candidates) is what
-- makes swings possible, because candidates change between elections.
-- COALESCE(..., 'Independent'): no party (NULL) means independent.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_group_primary AS
SELECT
  f.ElectionYear,
  d.DistrictID,
  d.DistrictName,
  COALESCE(p.PartyGroup, 'Independent') AS PartyGroup,
  SUM(pv.Votes) AS Votes,
  ROUND(100 * SUM(pv.Votes) / f.FormalVotes, 2) AS VotePct
FROM PRIMARY_VOTES pv
JOIN CANDIDATES c        ON c.CandidateID = pv.CandidateID
JOIN DISTRICTS d         ON d.DistrictID  = c.DistrictID
LEFT JOIN PARTIES p      ON p.PartyID     = c.PartyID        -- LEFT keeps independents
JOIN v_district_formal f ON f.ElectionID  = c.ElectionID
                        AND f.DistrictID  = c.DistrictID
-- GROUP BY the plain p.PartyGroup (NULL = independents, grouped together),
-- not the COALESCE(...) expression: MySQL 8's strict ONLY_FULL_GROUP_BY mode
-- rejects grouping by an expression it can't match to the SELECT list.
GROUP BY f.ElectionYear, d.DistrictID, d.DistrictName, p.PartyGroup, f.FormalVotes;


-- ---------------------------------------------------------------------
-- A3. v_state_primary                      (feeds QUERY 1)
-- Statewide primary vote % per party group per election.
-- The subquery in the SELECT finds that year's statewide formal total;
-- it's "correlated" because it uses g.ElectionYear from the outer query.
-- NOTE: 2022 has 87 districts (no Narracan), 2026 has 88. For a fair
-- statewide SWING, QUERY 1b compares the 87 seats both years have.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_state_primary AS
SELECT
  g.ElectionYear,
  g.PartyGroup,
  SUM(g.Votes) AS Votes,
  ROUND(100 * SUM(g.Votes) /
        (SELECT SUM(f.FormalVotes) FROM v_district_formal f
         WHERE f.ElectionYear = g.ElectionYear), 2) AS VotePct
FROM v_group_primary g
GROUP BY g.ElectionYear, g.PartyGroup;


-- ---------------------------------------------------------------------
-- A4. v_primary_swing                      (feeds QUERY 2)
-- One row per district per party group: % in 2022, % in 2026, swing.
--
-- THE PIVOT TRICK ("conditional aggregation"):
--   v_group_primary has one row per YEAR. We want the two years side
--   by side as columns. So we GROUP BY district + group, and use
--     MAX(CASE WHEN year = 2022 THEN VotePct END)
--   The CASE gives the % on the 2022 row and NULL on the 2026 row;
--   MAX() ignores NULLs, so it picks out the 2022 value.
--
-- A NULL % means the group didn't run a candidate that year.
-- Swing treats "didn't run" as 0%, the usual convention, so a party
-- that ran for the first time shows its whole vote as swing.
--
-- Only districts with results in BOTH years (so not Narracan).
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_primary_swing AS
SELECT
  g.DistrictID,
  g.DistrictName,
  g.PartyGroup,
  MAX(CASE WHEN g.ElectionYear = 2022 THEN g.VotePct END) AS Pct2022,
  MAX(CASE WHEN g.ElectionYear = 2026 THEN g.VotePct END) AS Pct2026,
  ROUND(COALESCE(MAX(CASE WHEN g.ElectionYear = 2026 THEN g.VotePct END), 0)
      - COALESCE(MAX(CASE WHEN g.ElectionYear = 2022 THEN g.VotePct END), 0), 2) AS Swing
FROM v_group_primary g
WHERE g.DistrictID IN (SELECT DistrictID FROM v_district_formal WHERE ElectionYear = 2022)
  AND g.DistrictID IN (SELECT DistrictID FROM v_district_formal WHERE ElectionYear = 2026)
GROUP BY g.DistrictID, g.DistrictName, g.PartyGroup;


-- ---------------------------------------------------------------------
-- A5. v_seat_changes                       (feeds QUERY 3)
-- Every district, with its 2022 and 2026 winner side by side and a
-- Status: 'Retained', 'Changed hands' or 'Undetermined (...)'.
--
-- Starts FROM DISTRICTS and LEFT JOINs the winners, so a district with
-- no winner yet still shows up (with NULLs) instead of vanishing.
-- That's how Narracan 2022 and the 2026 seats with no 2CP appear as
-- 'Undetermined' rather than silently missing from the list.
--
-- Source2022/Source2026 say whether each winner is DECLARED or only the
-- provisional 2CP leader (see v_district_winner in 01_schema.sql).
--
-- Compared by PARTY GROUP: Liberal -> Nationals is 'Retained' (both
-- Coalition). Independents are the exception: a DIFFERENT independent
-- winning counts as 'Changed hands'.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_seat_changes AS
SELECT
  d.DistrictID,
  d.DistrictName,
  w22.Winner     AS Winner2022,
  w22.Party      AS Party2022,
  w22.PartyGroup AS Group2022,
  w22.Margin     AS Margin2022,
  w22.WinnerSource AS Source2022,
  w26.Winner     AS Winner2026,
  w26.Party      AS Party2026,
  w26.PartyGroup AS Group2026,
  w26.Margin     AS Margin2026,
  w26.WinnerSource AS Source2026,          -- 'Declared' or 'Provisional (2CP lead)'
  CASE
    WHEN w22.DistrictID IS NULL THEN 'Undetermined (no 2022 result)'
    WHEN w26.DistrictID IS NULL THEN 'Undetermined (2026 2CP not published)'
    WHEN w22.PartyGroup = 'Independent' AND w22.Winner <> w26.Winner THEN 'Changed hands'
    WHEN w22.PartyGroup = w26.PartyGroup THEN 'Retained'
    ELSE 'Changed hands'
  END AS Status
FROM DISTRICTS d
LEFT JOIN v_district_winner w22 ON w22.DistrictID = d.DistrictID AND w22.ElectionYear = 2022
LEFT JOIN v_district_winner w26 ON w26.DistrictID = d.DistrictID AND w26.ElectionYear = 2026;


-- ---------------------------------------------------------------------
-- A6. v_tcp_group and v_tcp_pair           (building blocks for A7)
-- v_tcp_group: 2CP % per party GROUP (normally 2 rows per district).
-- v_tcp_pair:  which two groups made the final two, as text like
--              'Coalition v Labor'. MIN/MAX put the pair in alphabetical
--              order, so 'Labor v Coalition' and 'Coalition v Labor'
--              come out identical and can be compared.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_tcp_group AS
SELECT
  t.ElectionYear,
  t.DistrictID,
  t.PartyGroup,
  SUM(t.Votes)   AS Votes,
  SUM(t.VotePct) AS VotePct
FROM v_district_tcp t
GROUP BY t.ElectionYear, t.DistrictID, t.PartyGroup;

CREATE OR REPLACE VIEW v_tcp_pair AS
SELECT
  t.ElectionYear,
  t.DistrictID,
  CONCAT(MIN(t.PartyGroup), ' v ', MAX(t.PartyGroup)) AS Pair
FROM v_district_tcp t
GROUP BY t.ElectionYear, t.DistrictID;


-- ---------------------------------------------------------------------
-- A7. v_tcp_swing                          (feeds QUERY 4)
-- 2CP swing, measured for the party group that WON in 2022.
--   e.g. Labor won 2022 with 60%, Labor got 48% in 2026: TcpSwing = -12.
-- Only calculated when the SAME two groups made the final two both
-- years (SamePair = 'Yes'). Otherwise TcpSwing is NULL, because a swing
-- between different matchups (Labor v Greens, then Labor v Coalition)
-- isn't a like-for-like comparison.
-- Inner JOINs: only districts with a 2CP count in both years appear.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_tcp_swing AS
SELECT
  d.DistrictID,
  d.DistrictName,
  p22.Pair       AS Pair2022,
  p26.Pair       AS Pair2026,
  CASE WHEN p22.Pair = p26.Pair THEN 'Yes' ELSE 'No' END AS SamePair,
  w22.PartyGroup AS MeasuredFor,           -- swing is for/against this group
  g22.VotePct    AS Tcp2022,
  g26.VotePct    AS Tcp2026,
  CASE WHEN p22.Pair = p26.Pair
       THEN ROUND(g26.VotePct - g22.VotePct, 2) END AS TcpSwing
FROM DISTRICTS d
JOIN v_tcp_pair p22        ON p22.DistrictID = d.DistrictID AND p22.ElectionYear = 2022
JOIN v_tcp_pair p26        ON p26.DistrictID = d.DistrictID AND p26.ElectionYear = 2026
JOIN v_district_winner w22 ON w22.DistrictID = d.DistrictID AND w22.ElectionYear = 2022
JOIN v_tcp_group g22       ON g22.DistrictID = d.DistrictID AND g22.ElectionYear = 2022
                          AND g22.PartyGroup = w22.PartyGroup
LEFT JOIN v_tcp_group g26  ON g26.DistrictID = d.DistrictID AND g26.ElectionYear = 2026
                          AND g26.PartyGroup = w22.PartyGroup;


-- ---------------------------------------------------------------------
-- A8. v_booth_group                        (feeds QUERY 5)
-- Primary vote per party group at every voting centre.
-- The derived table 'bt' (a subquery in FROM) works out each centre's
-- formal vote total, so we can turn votes into a %.
-- NULLIF(x, 0) turns 0 into NULL, so a centre with no formal votes gives
-- NULL instead of a divide-by-zero error.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_booth_group AS
SELECT
  e.ElectionYear,
  d.DistrictID,
  d.DistrictName,
  v.CentreID,
  v.CentreName,
  v.CentreType,
  COALESCE(p.PartyGroup, 'Independent') AS PartyGroup,
  SUM(pv.Votes) AS Votes,
  bt.BoothFormal,
  ROUND(100 * SUM(pv.Votes) / NULLIF(bt.BoothFormal, 0), 2) AS VotePct
FROM PRIMARY_VOTES pv
JOIN VOTING_CENTRES v ON v.CentreID    = pv.CentreID
JOIN ELECTIONS e      ON e.ElectionID  = v.ElectionID
JOIN DISTRICTS d      ON d.DistrictID  = v.DistrictID
JOIN CANDIDATES c     ON c.CandidateID = pv.CandidateID
LEFT JOIN PARTIES p   ON p.PartyID     = c.PartyID
JOIN (
  SELECT CentreID, SUM(Votes) AS BoothFormal
  FROM PRIMARY_VOTES
  GROUP BY CentreID
) bt ON bt.CentreID = v.CentreID
-- Plain p.PartyGroup in GROUP BY, for the same strict-mode reason as A2.
GROUP BY e.ElectionYear, d.DistrictID, d.DistrictName, v.CentreID, v.CentreName,
         v.CentreType, p.PartyGroup, bt.BoothFormal;


-- ---------------------------------------------------------------------
-- A9. v_booth_match
-- Pairs up the SAME booth across the two elections: same district,
-- same name. Election Day booths only: "Postal votes" or an early
-- voting centre isn't a fixed place where the same neighbourhood votes.
-- The = on CentreName ignores capitals (the database's _ci collation),
-- so 'St Kilda park' would still match 'St Kilda Park'.
-- Booths that opened, closed or were renamed simply don't match.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_booth_match AS
SELECT
  v26.DistrictID,
  v26.CentreName,
  v22.CentreID         AS Centre2022,
  v26.CentreID         AS Centre2026,
  v26.TotalVotesPolled AS Polled2026
FROM VOTING_CENTRES v26
JOIN ELECTIONS e26      ON e26.ElectionID = v26.ElectionID AND e26.ElectionYear = 2026
JOIN VOTING_CENTRES v22 ON v22.DistrictID = v26.DistrictID
                       AND v22.CentreName = v26.CentreName
JOIN ELECTIONS e22      ON e22.ElectionID = v22.ElectionID AND e22.ElectionYear = 2022
WHERE v26.CentreType = 'Election Day'
  AND v22.CentreType = 'Election Day';


-- ---------------------------------------------------------------------
-- A10. v_booth_swing                       (feeds QUERY 5)
-- Primary vote swing per party group at each matched booth.
-- Same pivot trick as A4, but this time the CASE checks WHICH centre
-- the row came from (the 2022 one or the 2026 one).
-- Polled2026 = votes cast at the booth in 2026, so tiny booths (where
-- a handful of votes makes a huge %) can be filtered out.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_booth_swing AS
SELECT
  m.DistrictID,
  d.DistrictName,
  m.CentreName,
  m.Polled2026,
  g.PartyGroup,
  MAX(CASE WHEN g.CentreID = m.Centre2022 THEN g.VotePct END) AS Pct2022,
  MAX(CASE WHEN g.CentreID = m.Centre2026 THEN g.VotePct END) AS Pct2026,
  ROUND(COALESCE(MAX(CASE WHEN g.CentreID = m.Centre2026 THEN g.VotePct END), 0)
      - COALESCE(MAX(CASE WHEN g.CentreID = m.Centre2022 THEN g.VotePct END), 0), 2) AS Swing
FROM v_booth_match m
JOIN DISTRICTS d      ON d.DistrictID = m.DistrictID
JOIN v_booth_group g  ON g.CentreID IN (m.Centre2022, m.Centre2026)
GROUP BY m.DistrictID, d.DistrictName, m.CentreName, m.Polled2026, g.PartyGroup;


-- ---------------------------------------------------------------------
-- A11. v_vote_method                       (feeds QUERY 6)
-- How people voted: on the day, early, by post, or other declaration
-- votes (absent, provisional, marked as voted).
-- Uses TotalVotesPolled (formal + informal) from each centre.
--
-- TWO DERIVED TABLES (subqueries in FROM):
--   m  labels every centre with its VoteMethod
--   yt works out each election's total votes (to turn counts into a %)
-- The outer query groups by the plain VoteMethod column. Grouping
-- directly by the CASE expression is rejected by MySQL 8's strict
-- ONLY_FULL_GROUP_BY mode; grouping by a derived table's column is fine.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_vote_method AS
SELECT
  m.ElectionYear,
  m.VoteMethod,
  SUM(m.TotalVotesPolled) AS Votes,
  ROUND(100 * SUM(m.TotalVotesPolled) / yt.YearTotal, 2) AS SharePct
FROM (
  SELECT
    e.ElectionID,
    e.ElectionYear,
    v.TotalVotesPolled,
    CASE
      WHEN v.CentreType = 'Election Day'             THEN 'Election day'
      WHEN v.CentreType IN ('Early', 'Mobile Early') THEN 'Early'
      WHEN v.CentreType = 'Postal'                   THEN 'Postal'
      ELSE 'Other declaration'
    END AS VoteMethod
  FROM VOTING_CENTRES v
  JOIN ELECTIONS e ON e.ElectionID = v.ElectionID
) m
JOIN (
  SELECT ElectionID, SUM(TotalVotesPolled) AS YearTotal
  FROM VOTING_CENTRES
  GROUP BY ElectionID
) yt ON yt.ElectionID = m.ElectionID
GROUP BY m.ElectionID, m.ElectionYear, m.VoteMethod, yt.YearTotal;


-- ---------------------------------------------------------------------
-- A12. v_district_turnout                  (feeds QUERY 7)
-- Turnout % = everyone who voted (formal + informal) / enrolled voters.
-- Informal % = informal votes / everyone who voted.
-- 2026 is still being counted, so its turnout will creep up until the
-- count is final.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_district_turnout AS
SELECT
  e.ElectionYear,
  d.DistrictID,
  d.DistrictName,
  s.Enrolment,
  s.FormalVotes,
  s.InformalVotes,
  ROUND(100 * (s.FormalVotes + s.InformalVotes) / NULLIF(s.Enrolment, 0), 2) AS TurnoutPct,
  ROUND(100 * s.InformalVotes / NULLIF(s.FormalVotes + s.InformalVotes, 0), 2) AS InformalPct
FROM DISTRICT_STATS s
JOIN ELECTIONS e ON e.ElectionID = s.ElectionID
JOIN DISTRICTS d ON d.DistrictID = s.DistrictID;


-- #####################################################################
-- PART B: EXAMPLE QUERIES  (run one at a time)
-- #####################################################################

-- ---------------------------------------------------------------------
-- QUERY 1a. Seats won by each party group, 2022 vs 2026.
-- Same pivot trick as A4: one column per year.
-- 2026 only counts seats with a published 2CP; the rest are listed
-- separately by QUERY 3b.
-- ---------------------------------------------------------------------
SELECT
  PartyGroup,
  SUM(CASE WHEN ElectionYear = 2022 THEN 1 ELSE 0 END) AS Seats2022,
  SUM(CASE WHEN ElectionYear = 2026 THEN 1 ELSE 0 END) AS Seats2026
FROM v_district_winner
GROUP BY PartyGroup
ORDER BY Seats2026 DESC;


-- ---------------------------------------------------------------------
-- QUERY 1b. Statewide primary vote and swing per party group,
-- counting only the 87 districts with results in both years, so the
-- comparison is fair (Narracan is left out of BOTH years).
-- ---------------------------------------------------------------------
SELECT
  g.PartyGroup,
  ROUND(100 * SUM(CASE WHEN g.ElectionYear = 2022 THEN g.Votes ELSE 0 END)
            / (SELECT SUM(FormalVotes) FROM v_district_formal
               WHERE ElectionYear = 2022), 2) AS Pct2022,
  ROUND(100 * SUM(CASE WHEN g.ElectionYear = 2026 THEN g.Votes ELSE 0 END)
            / (SELECT SUM(FormalVotes) FROM v_district_formal
               WHERE ElectionYear = 2026
                 AND DistrictID IN (SELECT DistrictID FROM v_district_formal
                                    WHERE ElectionYear = 2022)), 2) AS Pct2026
FROM v_group_primary g
WHERE g.DistrictID IN (SELECT DistrictID FROM v_district_formal WHERE ElectionYear = 2022)
GROUP BY g.PartyGroup
ORDER BY Pct2026 DESC;
-- (Swing = Pct2026 - Pct2022. Left as two columns so you can see both.)


-- ---------------------------------------------------------------------
-- QUERY 2a. The 10 biggest primary vote swings TO One Nation.
-- Change 'One Nation' to any group ('Labor', 'Coalition', 'Greens', ...).
-- ---------------------------------------------------------------------
SELECT DistrictName, Pct2022, Pct2026, Swing
FROM v_primary_swing
WHERE PartyGroup = 'One Nation'
ORDER BY Swing DESC
LIMIT 10;


-- ---------------------------------------------------------------------
-- QUERY 2b. Labor's primary vote swing in every seat, worst first.
-- ---------------------------------------------------------------------
SELECT DistrictName, Pct2022, Pct2026, Swing
FROM v_primary_swing
WHERE PartyGroup = 'Labor'
ORDER BY Swing ASC;


-- ---------------------------------------------------------------------
-- QUERY 3a. Seats that changed hands.
-- ---------------------------------------------------------------------
SELECT DistrictName, Winner2022, Party2022, Winner2026, Party2026, Margin2026
FROM v_seat_changes
WHERE Status = 'Changed hands'
ORDER BY Group2022, DistrictName;


-- ---------------------------------------------------------------------
-- QUERY 3b. How many seats in each status, and which are undetermined.
-- ---------------------------------------------------------------------
SELECT Status, COUNT(*) AS Seats
FROM v_seat_changes
GROUP BY Status;

SELECT DistrictName, Status
FROM v_seat_changes
WHERE Status LIKE 'Undetermined%'
ORDER BY DistrictName;


-- ---------------------------------------------------------------------
-- QUERY 3c. Changes summarised as "from -> to" (e.g. Labor -> Coalition).
-- ---------------------------------------------------------------------
SELECT CONCAT(Group2022, ' -> ', Group2026) AS SeatChange, COUNT(*) AS Seats
FROM v_seat_changes
WHERE Status = 'Changed hands'
GROUP BY Group2022, Group2026
ORDER BY Seats DESC;


-- ---------------------------------------------------------------------
-- QUERY 4a. 2CP swings in like-for-like contests, biggest swings
-- against the 2022 winner first.
-- ---------------------------------------------------------------------
SELECT DistrictName, Pair2026, MeasuredFor, Tcp2022, Tcp2026, TcpSwing
FROM v_tcp_swing
WHERE SamePair = 'Yes'
ORDER BY TcpSwing ASC;


-- ---------------------------------------------------------------------
-- QUERY 4b. Seats where the final two changed (e.g. 2022 was
-- Labor v Coalition, 2026 is Labor v One Nation).
-- ---------------------------------------------------------------------
SELECT DistrictName, Pair2022, Pair2026
FROM v_tcp_swing
WHERE SamePair = 'No'
ORDER BY DistrictName;


-- ---------------------------------------------------------------------
-- QUERY 4c. Average 2CP swing for Labor v Coalition seats, measured
-- for whichever group held the seat (grouped by that group).
-- ---------------------------------------------------------------------
SELECT MeasuredFor, COUNT(*) AS Seats, ROUND(AVG(TcpSwing), 2) AS AvgTcpSwing
FROM v_tcp_swing
WHERE SamePair = 'Yes' AND Pair2026 = 'Coalition v Labor'
GROUP BY MeasuredFor;


-- ---------------------------------------------------------------------
-- QUERY 5a. All booth results for one district (change the name).
-- ---------------------------------------------------------------------
SELECT ElectionYear, CentreName, CentreType, PartyGroup, Votes, VotePct
FROM v_booth_group
WHERE DistrictName = 'Albert Park'
ORDER BY ElectionYear, CentreName, Votes DESC;


-- ---------------------------------------------------------------------
-- QUERY 5b. The 10 booths with the biggest swing TO the Coalition,
-- ignoring tiny booths (under 300 votes) where a few votes = a big %.
-- ---------------------------------------------------------------------
SELECT DistrictName, CentreName, Polled2026, Pct2022, Pct2026, Swing
FROM v_booth_swing
WHERE PartyGroup = 'Coalition' AND Polled2026 >= 300
ORDER BY Swing DESC
LIMIT 10;


-- ---------------------------------------------------------------------
-- QUERY 5c. How many booths matched across the two elections,
-- per district (booths that closed/opened/renamed don't match).
-- ---------------------------------------------------------------------
SELECT d.DistrictName, COUNT(*) AS MatchedBooths
FROM v_booth_match m
JOIN DISTRICTS d ON d.DistrictID = m.DistrictID
GROUP BY d.DistrictName
ORDER BY MatchedBooths;


-- ---------------------------------------------------------------------
-- QUERY 6. How people voted, 2022 vs 2026.
-- ---------------------------------------------------------------------
SELECT ElectionYear, VoteMethod, Votes, SharePct
FROM v_vote_method
ORDER BY VoteMethod, ElectionYear;


-- ---------------------------------------------------------------------
-- QUERY 7a. Statewide turnout and informal vote per election.
-- Adds up the raw counts first, THEN divides (averaging each seat's %
-- would give small seats the same weight as big ones).
-- ---------------------------------------------------------------------
SELECT
  ElectionYear,
  SUM(Enrolment) AS Enrolment,
  ROUND(100 * SUM(FormalVotes + InformalVotes) / SUM(Enrolment), 2) AS TurnoutPct,
  ROUND(100 * SUM(InformalVotes) / SUM(FormalVotes + InformalVotes), 2) AS InformalPct
FROM v_district_turnout
GROUP BY ElectionYear;


-- ---------------------------------------------------------------------
-- QUERY 7b. The 10 seats with the highest informal vote in 2026.
-- ---------------------------------------------------------------------
SELECT DistrictName, InformalPct, TurnoutPct
FROM v_district_turnout
WHERE ElectionYear = 2026
ORDER BY InformalPct DESC
LIMIT 10;
