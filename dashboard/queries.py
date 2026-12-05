"""
queries.py
==========
Every query the dashboard runs, in one place.

Each entry is  name -> SQL.  The dashboard (data.py) runs these against
MySQL, and export_snapshot.py runs the SAME ones to write the snapshot
CSVs for the online version. Keeping them in one file means the two can
never drift apart.

All the real work (adding up booths, swings, winners) already happens in
the views from 01_schema.sql and 02_queries.sql. These queries just pick
columns and join on the region, so the dashboard never redoes the maths.

This file deliberately imports nothing (no Streamlit, no database), so
any script can use it.
"""

QUERIES = {
    # Which elections are loaded, and is each one final? (drives the
    # "provisional results" banner)
    "elections": """
        SELECT ElectionYear, ElectionDate, IsFinal
        FROM ELECTIONS
        ORDER BY ElectionYear
    """,

    # Every district with its region (for the region filter).
    "districts": """
        SELECT DistrictID, DistrictName, RegionName
        FROM DISTRICTS
        ORDER BY DistrictName
    """,

    # Winner of each district, each year: the DECLARED winner where the seat
    # has been declared, otherwise the 2CP leader (WinnerSource says which).
    "winners": """
        SELECT w.ElectionYear, w.DistrictID, w.DistrictName, w.Winner,
               w.Party, w.PartyGroup, w.TcpPct, w.Margin, w.WinnerSource
        FROM v_district_winner w
    """,

    # 2022 vs 2026 winner side by side, with Status (Retained / Changed hands / Undetermined).
    "seat_changes": """
        SELECT s.*, d.RegionName
        FROM v_seat_changes s
        JOIN DISTRICTS d ON d.DistrictID = s.DistrictID
    """,

    # Statewide primary vote % per party group per year.
    "state_primary": """
        SELECT ElectionYear, PartyGroup, Votes, VotePct
        FROM v_state_primary
    """,

    # Primary vote per party group per district per year (map + seat explorer).
    "group_primary": """
        SELECT ElectionYear, DistrictID, DistrictName, PartyGroup, Votes, VotePct
        FROM v_group_primary
    """,

    # 2022 -> 2026 primary swing per party group per district.
    "primary_swing": """
        SELECT DistrictID, DistrictName, PartyGroup, Pct2022, Pct2026, Swing
        FROM v_primary_swing
    """,

    # Per CANDIDATE primary results (seat explorer's candidate table).
    "candidate_primary": """
        SELECT ElectionYear, DistrictID, DistrictName, FullName, Party,
               PartyGroup, Votes, VotePct
        FROM v_district_primary
    """,

    # Per candidate 2CP results.
    "candidate_tcp": """
        SELECT ElectionYear, DistrictID, DistrictName, FullName, Party,
               PartyGroup, Votes, VotePct
        FROM v_district_tcp
    """,

    # 2CP swing where the same two groups made the final two both years.
    "tcp_swing": """
        SELECT DistrictID, DistrictName, Pair2022, Pair2026, SamePair,
               MeasuredFor, Tcp2022, Tcp2026, TcpSwing
        FROM v_tcp_swing
    """,

    # Primary vote per party group at every voting centre (seat explorer).
    "booth_group": """
        SELECT ElectionYear, DistrictID, DistrictName, CentreName, CentreType,
               PartyGroup, Votes, BoothFormal, VotePct
        FROM v_booth_group
    """,

    # Booth-level swing at booths that exist in both years (booths tab).
    "booth_swing": """
        SELECT b.DistrictID, b.DistrictName, d.RegionName, b.CentreName,
               b.Polled2026, b.PartyGroup, b.Pct2022, b.Pct2026, b.Swing
        FROM v_booth_swing b
        JOIN DISTRICTS d ON d.DistrictID = b.DistrictID
    """,

    # Election day / early / postal / other, per year.
    "vote_method": """
        SELECT ElectionYear, VoteMethod, Votes, SharePct
        FROM v_vote_method
    """,

    # ---- Census (Batch 4). Optional: the app still works without these.
    # 2021 Census profile per district (percentages worked out in the view).
    "census_profile": """
        SELECT * FROM v_census_profile
    """,

    # Same, one row per district per measure (feeds the scatter plot).
    "census_long": """
        SELECT DistrictID, Measure, Value FROM v_census_long
    """,

    # Census measure x party group correlations (the SQL Pearson formula).
    "census_corr": """
        SELECT Measure, PartyGroup, Outcome, Districts, r
        FROM v_census_swing_correlation
    """,

    # Victoria-wide figures, worked out from the COUNTS (adding counts then
    # dividing is exact; averaging the 88 districts' % would not be).
    "census_state": """
        SELECT
          ROUND(100 * SUM(Age65Plus)     / SUM(Population), 1)       AS PctAge65Plus,
          ROUND(100 * SUM(BornOverseas)  / SUM(BirthplaceStated), 1) AS PctBornOverseas,
          ROUND(100 * SUM(DegreeHolders) / SUM(Age15Plus), 1)        AS PctDegree,
          ROUND(100 * SUM(Renting)       / SUM(Dwellings), 1)        AS PctRenting,
          ROUND(100 * SUM(NoReligion)    / SUM(ReligionTotal - ReligionNotStated), 1) AS PctNoReligion,
          ROUND(100 * SUM(Unemployed)    / SUM(LabourForce), 1)      AS UnemploymentRate
        FROM CENSUS_DISTRICT
    """,

    # Turnout and informal vote per district per year.
    "turnout": """
        SELECT t.ElectionYear, t.DistrictID, t.DistrictName, d.RegionName,
               t.Enrolment, t.FormalVotes, t.InformalVotes, t.TurnoutPct, t.InformalPct
        FROM v_district_turnout t
        JOIN DISTRICTS d ON d.DistrictID = t.DistrictID
    """,
}
