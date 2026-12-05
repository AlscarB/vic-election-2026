-- =====================================================================
-- 01_schema.sql
-- Victorian state election results database (Legislative Assembly)
--
-- Creates the vic_elections database, its tables, and the core views
-- that turn booth-level votes into district totals.
--
-- RE-RUNNING THIS FILE WIPES THE DATABASE. That's on purpose: the
-- loader script fills it back up from the CSVs in a few seconds.
--
-- Works on MySQL 8.0.16+ (needed for CHECK constraints to actually be
-- enforced) and MariaDB 10.4+.
-- =====================================================================

DROP DATABASE IF EXISTS vic_elections;
CREATE DATABASE vic_elections
  CHARACTER SET utf8mb4          -- full Unicode, handles any candidate name
  COLLATE utf8mb4_unicode_ci;    -- case-insensitive comparisons
USE vic_elections;


-- ---------------------------------------------------------------------
-- ELECTIONS
-- One row per election we've loaded (2022, 2026).
-- IsFinal = FALSE while the VEC is still counting, so the dashboard
-- can show a "provisional" warning.
-- ---------------------------------------------------------------------
CREATE TABLE ELECTIONS (
  ElectionID    INT       NOT NULL AUTO_INCREMENT,
  ElectionYear  SMALLINT  NOT NULL,
  ElectionDate  DATE      NOT NULL,
  IsFinal       BOOLEAN   NOT NULL DEFAULT FALSE,
  PRIMARY KEY (ElectionID),
  CONSTRAINT uq_election_year UNIQUE (ElectionYear)
) ENGINE=InnoDB;


-- ---------------------------------------------------------------------
-- DISTRICTS
-- The 88 lower house seats. Shared by both elections, because 2026
-- used the same boundaries as 2022 (no redivision in between).
-- RegionName = which upper house region the district sits in. It's
-- NULL for now; we fill it from the boundary file in the dashboard batch.
-- ---------------------------------------------------------------------
CREATE TABLE DISTRICTS (
  DistrictID    INT          NOT NULL AUTO_INCREMENT,
  DistrictName  VARCHAR(50)  NOT NULL,
  RegionName    VARCHAR(50)  NULL,
  PRIMARY KEY (DistrictID),
  CONSTRAINT uq_district_name UNIQUE (DistrictName)
) ENGINE=InnoDB;


-- ---------------------------------------------------------------------
-- PARTIES
-- One row per party (cleaned-up name, not the raw VEC text: the VEC
-- called Labor "Australian Labor Party - Victorian Branch" in 2022 and
-- "Australian Labor Party" in 2026, and we want those to be ONE party).
--
-- PartyGroup lumps parties together for swing/seat maths:
--   Liberal + Nationals -> 'Coalition'
-- so a seat going Liberal -> Nationals doesn't count as "changed hands".
-- ColourHex is the colour used on the dashboard map.
-- ---------------------------------------------------------------------
CREATE TABLE PARTIES (
  PartyID     INT           NOT NULL AUTO_INCREMENT,
  PartyName   VARCHAR(100)  NOT NULL,
  ShortName   VARCHAR(20)   NOT NULL,
  PartyGroup  VARCHAR(20)   NOT NULL,
  ColourHex   CHAR(7)       NOT NULL DEFAULT '#9E9E9E',
  PRIMARY KEY (PartyID),
  CONSTRAINT uq_party_name UNIQUE (PartyName),
  CONSTRAINT chk_party_group
    CHECK (PartyGroup IN ('Labor', 'Coalition', 'Greens', 'One Nation', 'Other')),
  CONSTRAINT chk_party_colour
    CHECK (ColourHex LIKE '#______')     -- '#' then exactly 6 characters
) ENGINE=InnoDB;


-- ---------------------------------------------------------------------
-- CANDIDATES
-- One row per candidate per election. Someone who ran in both 2022 and
-- 2026 gets two rows (different election, maybe different seat/party).
-- PartyID is NULL for independents (no party = no row to point to).
-- BallotPosition = their position on the ballot paper (1 = top).
--
-- IsElected: TRUE for the DECLARED winner (from the VEC's "Elected
-- member" line). FinalTcpVotes: the candidate's votes after the official
-- distribution of preferences (NULL until the seat is declared, and for
-- everyone except the final two). See v_district_winner for why these
-- matter: the early 2CP count can disagree with the official result.
-- ---------------------------------------------------------------------
CREATE TABLE CANDIDATES (
  CandidateID     INT           NOT NULL AUTO_INCREMENT,
  FullName        VARCHAR(100)  NOT NULL,    -- VEC format: "SURNAME, Given"
  BallotPosition  TINYINT       NOT NULL,
  ElectionID      INT           NOT NULL,
  DistrictID      INT           NOT NULL,
  PartyID         INT           NULL,
  IsElected       BOOLEAN       NOT NULL DEFAULT FALSE,
  FinalTcpVotes   INT           NULL,
  PRIMARY KEY (CandidateID),
  -- Same name can't appear twice on one ballot paper.
  CONSTRAINT uq_candidate UNIQUE (ElectionID, DistrictID, FullName),
  CONSTRAINT chk_ballot_pos CHECK (BallotPosition >= 1),
  CONSTRAINT chk_final_tcp  CHECK (FinalTcpVotes IS NULL OR FinalTcpVotes >= 0),
  -- RESTRICT: can't delete an election/district/party that candidates use.
  CONSTRAINT fk_cand_election FOREIGN KEY (ElectionID)
    REFERENCES ELECTIONS (ElectionID) ON DELETE RESTRICT,
  CONSTRAINT fk_cand_district FOREIGN KEY (DistrictID)
    REFERENCES DISTRICTS (DistrictID) ON DELETE RESTRICT,
  CONSTRAINT fk_cand_party FOREIGN KEY (PartyID)
    REFERENCES PARTIES (PartyID) ON DELETE RESTRICT
) ENGINE=InnoDB;


-- ---------------------------------------------------------------------
-- VOTING_CENTRES
-- Anywhere votes were counted for a district at one election:
--   real booths      ("Bridport")                 -> 'Election Day'
--   early centres    ("Melbourne - EVC 1", 2026)  -> 'Early'
--   lumped groups    ("Postal votes", "Absent votes", "Early votes" in 2022)
--
-- Treating postal/absent/etc. as "centres" means:
--   SUM of every centre's votes = the district's total. No gaps.
--
-- One row per election, because booths open, close and get renamed
-- between elections. Booth swings match booths by name in a query.
-- InformalVotes and TotalVotesPolled come from the first preference count.
-- ---------------------------------------------------------------------
CREATE TABLE VOTING_CENTRES (
  CentreID          INT           NOT NULL AUTO_INCREMENT,
  CentreName        VARCHAR(100)  NOT NULL,
  CentreType        VARCHAR(20)   NOT NULL,
  InformalVotes     INT           NOT NULL DEFAULT 0,
  TotalVotesPolled  INT           NOT NULL DEFAULT 0,
  ElectionID        INT           NOT NULL,
  DistrictID        INT           NOT NULL,
  PRIMARY KEY (CentreID),
  CONSTRAINT uq_centre UNIQUE (ElectionID, DistrictID, CentreName),
  CONSTRAINT chk_centre_type CHECK (CentreType IN
    ('Election Day', 'Early', 'Mobile Early', 'Postal', 'Absent',
     'Provisional', 'Marked As Voted', 'Other')),
  CONSTRAINT chk_centre_votes CHECK (InformalVotes >= 0 AND TotalVotesPolled >= 0),
  CONSTRAINT fk_centre_election FOREIGN KEY (ElectionID)
    REFERENCES ELECTIONS (ElectionID) ON DELETE RESTRICT,
  CONSTRAINT fk_centre_district FOREIGN KEY (DistrictID)
    REFERENCES DISTRICTS (DistrictID) ON DELETE RESTRICT
) ENGINE=InnoDB;


-- ---------------------------------------------------------------------
-- PRIMARY_VOTES  (bridging table: VOTING_CENTRES M:N CANDIDATES)
-- First preference votes for one candidate at one centre.
-- Composite PK: each centre/candidate pair appears once.
-- CASCADE: these rows mean nothing without their centre or candidate,
-- so if either is deleted, its vote rows go too (same idea as
-- PetBreeds -> Pets in the pet registration project).
-- ---------------------------------------------------------------------
CREATE TABLE PRIMARY_VOTES (
  CentreID     INT  NOT NULL,
  CandidateID  INT  NOT NULL,
  Votes        INT  NOT NULL,
  PRIMARY KEY (CentreID, CandidateID),
  CONSTRAINT chk_primary_votes CHECK (Votes >= 0),
  CONSTRAINT fk_pv_centre FOREIGN KEY (CentreID)
    REFERENCES VOTING_CENTRES (CentreID) ON DELETE CASCADE,
  CONSTRAINT fk_pv_candidate FOREIGN KEY (CandidateID)
    REFERENCES CANDIDATES (CandidateID) ON DELETE CASCADE
) ENGINE=InnoDB;


-- ---------------------------------------------------------------------
-- TCP_VOTES  (same shape as PRIMARY_VOTES)
-- Two-candidate-preferred votes: after preferences are distributed,
-- how the votes split between the final two candidates at each centre.
-- Only 2 candidates per district have rows here.
-- ---------------------------------------------------------------------
CREATE TABLE TCP_VOTES (
  CentreID     INT  NOT NULL,
  CandidateID  INT  NOT NULL,
  Votes        INT  NOT NULL,
  PRIMARY KEY (CentreID, CandidateID),
  CONSTRAINT chk_tcp_votes CHECK (Votes >= 0),
  CONSTRAINT fk_tcp_centre FOREIGN KEY (CentreID)
    REFERENCES VOTING_CENTRES (CentreID) ON DELETE CASCADE,
  CONSTRAINT fk_tcp_candidate FOREIGN KEY (CandidateID)
    REFERENCES CANDIDATES (CandidateID) ON DELETE CASCADE
) ENGINE=InnoDB;


-- ---------------------------------------------------------------------
-- DISTRICT_STATS
-- The headline figures the VEC prints on each district page.
-- Composite PK (ElectionID, DistrictID): one row per district per election.
-- Turnout % = (FormalVotes + InformalVotes) / Enrolment, calculated
-- in queries rather than stored (stored percentages go stale).
-- ---------------------------------------------------------------------
CREATE TABLE DISTRICT_STATS (
  ElectionID     INT  NOT NULL,
  DistrictID     INT  NOT NULL,
  Enrolment      INT  NULL,
  FormalVotes    INT  NULL,
  InformalVotes  INT  NULL,
  PRIMARY KEY (ElectionID, DistrictID),
  CONSTRAINT chk_stats CHECK (Enrolment >= 0 AND FormalVotes >= 0 AND InformalVotes >= 0),
  CONSTRAINT fk_stats_election FOREIGN KEY (ElectionID)
    REFERENCES ELECTIONS (ElectionID) ON DELETE CASCADE,
  CONSTRAINT fk_stats_district FOREIGN KEY (DistrictID)
    REFERENCES DISTRICTS (DistrictID) ON DELETE RESTRICT
) ENGINE=InnoDB;


-- =====================================================================
-- CORE VIEWS
-- A view is a saved SELECT you can query like a table. These do the
-- "add up all the booths" work once, so every later query (and the
-- dashboard) can just SELECT from them.
-- =====================================================================

-- ---------------------------------------------------------------------
-- v_district_primary
-- First preference votes per candidate per district, with their % of
-- the district's formal vote.
--   * Inner query (dt): total formal votes per district per election.
--   * Outer query: each candidate's total, divided by that.
--   * COALESCE turns a NULL party (independent) into 'IND' / 'Independent'.
-- ---------------------------------------------------------------------
CREATE VIEW v_district_primary AS
SELECT
  e.ElectionYear,
  d.DistrictID,
  d.DistrictName,
  c.CandidateID,
  c.FullName,
  COALESCE(p.ShortName, 'IND')          AS Party,
  COALESCE(p.PartyGroup, 'Independent') AS PartyGroup,
  SUM(pv.Votes)                         AS Votes,
  ROUND(100 * SUM(pv.Votes) / dt.DistrictFormal, 2) AS VotePct
FROM PRIMARY_VOTES pv
JOIN CANDIDATES c   ON c.CandidateID = pv.CandidateID
JOIN ELECTIONS e    ON e.ElectionID  = c.ElectionID
JOIN DISTRICTS d    ON d.DistrictID  = c.DistrictID
LEFT JOIN PARTIES p ON p.PartyID     = c.PartyID   -- LEFT keeps independents
JOIN (
  SELECT c2.ElectionID, c2.DistrictID, SUM(pv2.Votes) AS DistrictFormal
  FROM PRIMARY_VOTES pv2
  JOIN CANDIDATES c2 ON c2.CandidateID = pv2.CandidateID
  GROUP BY c2.ElectionID, c2.DistrictID
) dt ON dt.ElectionID = c.ElectionID AND dt.DistrictID = c.DistrictID
GROUP BY e.ElectionYear, d.DistrictID, d.DistrictName, c.CandidateID,
         c.FullName, p.ShortName, p.PartyGroup, dt.DistrictFormal;


-- ---------------------------------------------------------------------
-- v_district_tcp
-- Same idea, for the two-candidate-preferred count.
-- ---------------------------------------------------------------------
CREATE VIEW v_district_tcp AS
SELECT
  e.ElectionYear,
  d.DistrictID,
  d.DistrictName,
  c.CandidateID,
  c.FullName,
  COALESCE(p.ShortName, 'IND')          AS Party,
  COALESCE(p.PartyGroup, 'Independent') AS PartyGroup,
  SUM(tv.Votes)                         AS Votes,
  ROUND(100 * SUM(tv.Votes) / dt.DistrictTcp, 2) AS VotePct
FROM TCP_VOTES tv
JOIN CANDIDATES c   ON c.CandidateID = tv.CandidateID
JOIN ELECTIONS e    ON e.ElectionID  = c.ElectionID
JOIN DISTRICTS d    ON d.DistrictID  = c.DistrictID
LEFT JOIN PARTIES p ON p.PartyID     = c.PartyID
JOIN (
  SELECT c2.ElectionID, c2.DistrictID, SUM(tv2.Votes) AS DistrictTcp
  FROM TCP_VOTES tv2
  JOIN CANDIDATES c2 ON c2.CandidateID = tv2.CandidateID
  GROUP BY c2.ElectionID, c2.DistrictID
) dt ON dt.ElectionID = c.ElectionID AND dt.DistrictID = c.DistrictID
GROUP BY e.ElectionYear, d.DistrictID, d.DistrictName, c.CandidateID,
         c.FullName, p.ShortName, p.PartyGroup, dt.DistrictTcp;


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
CREATE VIEW v_district_winner AS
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
