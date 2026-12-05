"""
load_data.py
============
Loads the CSVs made by scrape_vec.py into the vic_elections MySQL database.

RUN 01_schema.sql FIRST (in MySQL Workbench or the mysql command line),
then run this from the project folder:

    python loader/load_data.py --user root

It asks for your MySQL password (typed input is hidden, and the password is
never saved in the code or on screen).

RE-RUNNABLE: for every election year it loads, it first deletes that year's
existing rows, then inserts fresh ones. So when the 2026 results become
final, just re-scrape and re-run this. No need to rebuild the database.

WHAT IT DOES, IN ORDER (parents before children, so foreign keys are happy):
  1. ELECTIONS       make sure the election row exists
  2. (clear out)     delete that election's old rows
  3. DISTRICTS       add any district names we haven't seen
  4. PARTIES         add parties from party_map.csv (+ any unknown ones)
  5. CANDIDATES
  6. VOTING_CENTRES
  7. PRIMARY_VOTES and TCP_VOTES
  8. DISTRICT_STATS
  All inside ONE transaction: if anything fails, nothing is half-loaded.
"""

import argparse
import csv
import getpass
import sys
from pathlib import Path

import mysql.connector

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
PARTY_MAP = PROJECT_ROOT / "loader" / "party_map.csv"

# Election dates (the VEC pages don't print them in a tidy way).
ELECTION_DATES = {2022: "2022-11-26", 2026: "2026-11-28"}


def read_csv(path: Path) -> list[dict]:
    """Read a CSV into a list of dicts. Missing file -> empty list."""
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def int_or_none(value):
    """'' -> None (stored as NULL), '123' -> 123."""
    return int(value) if value not in ("", None) else None


def k(text: str) -> str:
    """Matching key for names: lowercase letters and digits ONLY.

    WHY: the VEC writes the same thing differently on different pages:
      'Marked As Voted votes' vs 'Marked as voted votes'   (capitals)
      'MATTHEWS-WARD' vs 'MATTHEWS‑WARD'                    (look-alike hyphens)
    Python compares text exactly, so it saw two different things. MySQL
    (with the '_ci' = case-insensitive collation) saw the same thing twice
    and rejected the duplicate. Stripping everything except letters and
    digits makes all of those variants one key, e.g. 'markedasvotedvotes'.
    Every lookup below goes through k(). The names actually STORED in the
    database keep their proper spelling; k() is only for matching.
    """
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def load_party_map() -> dict:
    """raw VEC party name -> (clean name, short name, group, colour)."""
    # Keyed by k(raw name), so look-alike dashes/capitals still match.
    return {k(r["raw_name"]): (r["party_name"], r["short_name"], r["party_group"], r["colour"])
            for r in read_csv(PARTY_MAP)}


def load_year(cur, year: int, final_years: set, party_map: dict) -> None:
    folder = RAW_DIR / str(year)
    districts = read_csv(folder / "districts.csv")
    candidates = read_csv(folder / "candidates.csv")
    centres = read_csv(folder / "centres.csv")
    primary = read_csv(folder / "primary_votes.csv")
    tcp = read_csv(folder / "tcp_votes.csv")
    if not candidates:
        print(f"  {year}: no CSVs found in {folder}, skipping")
        return
    print(f"\n=== Loading {year} ===")

    # ---- 1. ELECTIONS: insert, or update IsFinal if it already exists.
    cur.execute(
        """INSERT INTO ELECTIONS (ElectionYear, ElectionDate, IsFinal)
           VALUES (%s, %s, %s)
           ON DUPLICATE KEY UPDATE IsFinal = VALUES(IsFinal)""",
        (year, ELECTION_DATES[year], year in final_years))
    cur.execute("SELECT ElectionID FROM ELECTIONS WHERE ElectionYear = %s", (year,))
    election_id = cur.fetchone()[0]

    # ---- 2. Clear this election's old data.
    # Deleting centres CASCADEs to PRIMARY_VOTES and TCP_VOTES.
    # Then candidates (their vote rows are already gone) and stats.
    cur.execute("DELETE FROM VOTING_CENTRES WHERE ElectionID = %s", (election_id,))
    cur.execute("DELETE FROM CANDIDATES WHERE ElectionID = %s", (election_id,))
    cur.execute("DELETE FROM DISTRICT_STATS WHERE ElectionID = %s", (election_id,))

    # ---- 3. DISTRICTS: INSERT IGNORE skips names that are already there
    # (the UNIQUE constraint on DistrictName would reject them anyway).
    names = sorted({r["district"] for r in candidates})
    cur.executemany("INSERT IGNORE INTO DISTRICTS (DistrictName) VALUES (%s)",
                    [(n,) for n in names])
    cur.execute("SELECT DistrictName, DistrictID FROM DISTRICTS")
    district_id = {k(n): i for n, i in cur.fetchall()}   # k(name) -> id lookup

    def did(name):
        """District name -> DistrictID, ignoring capitals/spaces."""
        return district_id[k(name)]

    # ---- 4. PARTIES
    unknown = set()
    for raw in sorted({r["party"] for r in candidates if r["party"]}):
        if k(raw) in party_map:
            name, short, group, colour = party_map[k(raw)]
        else:
            # Not in party_map.csv: add it as 'Other' in grey and tell the user,
            # so they can add a proper row to the map and re-run.
            unknown.add(raw)
            name, short, group, colour = raw, raw[:20], "Other", "#9E9E9E"
        cur.execute(
            """INSERT IGNORE INTO PARTIES (PartyName, ShortName, PartyGroup, ColourHex)
               VALUES (%s, %s, %s, %s)""", (name, short, group, colour))
    cur.execute("SELECT PartyName, PartyID FROM PARTIES")
    party_id = {k(n): i for n, i in cur.fetchall()}

    def party_for(raw):
        """Raw VEC party text -> PartyID (None = independent)."""
        if not raw:
            return None
        clean_name = party_map[k(raw)][0] if k(raw) in party_map else raw
        return party_id[k(clean_name)]

    # ---- 5. CANDIDATES
    # IsElected / FinalTcpVotes come from the OFFICIAL distribution of preferences
    # (blank until a seat is declared). .get() keeps older CSVs without them working.
    cur.executemany(
        """INSERT INTO CANDIDATES
             (FullName, BallotPosition, ElectionID, DistrictID, PartyID, IsElected, FinalTcpVotes)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        [(r["candidate"], int(r["ballot_position"]), election_id,
          did(r["district"]), party_for(r["party"]),
          int(r.get("is_elected") or 0), int_or_none(r.get("final_tcp_votes")))
         for r in candidates])
    cur.execute("""SELECT d.DistrictName, c.FullName, c.CandidateID
                   FROM CANDIDATES c JOIN DISTRICTS d ON d.DistrictID = c.DistrictID
                   WHERE c.ElectionID = %s""", (election_id,))
    # (k(district), k(name)) -> id
    cand_id = {(k(d), k(n)): i for d, n, i in cur.fetchall()}

    # ---- 6. VOTING_CENTRES
    # Key every centre by (k(district), k(centre)) so 'Marked As Voted votes'
    # on one page and 'Marked as voted votes' on another become ONE centre.
    # The first-pref page's spelling is the one that gets stored.
    centre_rows = {}
    for r in centres:
        centre_rows.setdefault((k(r["district"]), k(r["centre"])), r)
    # The 2CP page sometimes lists a centre the first-pref page doesn't.
    # Add those extras with 0 informal/total (they had no first-pref row).
    for r in tcp:
        key = (k(r["district"]), k(r["centre"]))
        if key not in centre_rows:
            centre_rows[key] = {"district": r["district"], "centre": r["centre"],
                                "centre_type": r["centre_type"],
                                "informal_votes": 0, "total_votes_polled": 0}
    cur.executemany(
        """INSERT INTO VOTING_CENTRES
             (CentreName, CentreType, InformalVotes, TotalVotesPolled, ElectionID, DistrictID)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        [(r["centre"], r["centre_type"], int(r["informal_votes"]),
          int(r["total_votes_polled"]), election_id, did(r["district"]))
         for r in centre_rows.values()])
    cur.execute("""SELECT d.DistrictName, v.CentreName, v.CentreID
                   FROM VOTING_CENTRES v JOIN DISTRICTS d ON d.DistrictID = v.DistrictID
                   WHERE v.ElectionID = %s""", (election_id,))
    centre_id = {(k(d), k(n)): i for d, n, i in cur.fetchall()}

    # ---- 7. VOTES (the big ones, thousands of rows each)
    def vote_rows(rows, label):
        """Turn CSV vote rows into (CentreID, CandidateID, Votes) tuples.
        If any candidate can't be matched, list ALL of them and stop,
        instead of crashing on the first one (so one run shows every problem)."""
        out, missing = [], set()
        for r in rows:
            cand = cand_id.get((k(r["district"]), k(r["candidate"])))
            if cand is None:
                missing.add((r["district"], r["candidate"]))
                continue
            out.append((centre_id[(k(r["district"]), k(r["centre"]))], cand, int(r["votes"])))
        if missing:
            print(f"  ! {label}: these candidates aren't in candidates.csv:")
            for dist, cand in sorted(missing):
                print(f"      {dist}: {cand}")
            raise ValueError(f"{len(missing)} unmatched candidate name(s) in {label}")
        return out

    cur.executemany("INSERT INTO PRIMARY_VOTES (CentreID, CandidateID, Votes) VALUES (%s,%s,%s)",
                    vote_rows(primary, "first preferences"))
    cur.executemany("INSERT INTO TCP_VOTES (CentreID, CandidateID, Votes) VALUES (%s,%s,%s)",
                    vote_rows(tcp, "2CP"))

    # ---- 8. DISTRICT_STATS
    cur.executemany(
        """INSERT INTO DISTRICT_STATS (ElectionID, DistrictID, Enrolment, FormalVotes, InformalVotes)
           VALUES (%s, %s, %s, %s, %s)""",
        [(election_id, did(r["district"]), int_or_none(r["enrolment"]),
          int_or_none(r["formal_votes"]), int_or_none(r["informal_votes"])) for r in districts])

    print(f"  districts {len(districts)}, candidates {len(candidates)}, "
          f"centres {len(centre_rows)}, primary rows {len(primary)}, tcp rows {len(tcp)}")
    if unknown:
        print("  ! Parties not in party_map.csv (added as 'Other', grey):")
        for u in sorted(unknown):
            print(f"      {u}")


def sanity_check(cur) -> None:
    """Compare our booth-summed formal votes with the VEC's headline figure
    for each district. Small gaps can happen mid-count (pages update at
    different times); big gaps mean something was misread."""
    cur.execute("""
        SELECT e.ElectionYear, d.DistrictName, s.FormalVotes, SUM(pv.Votes)
        FROM DISTRICT_STATS s
        JOIN ELECTIONS e ON e.ElectionID = s.ElectionID
        JOIN DISTRICTS d ON d.DistrictID = s.DistrictID
        JOIN CANDIDATES c ON c.ElectionID = s.ElectionID AND c.DistrictID = s.DistrictID
        JOIN PRIMARY_VOTES pv ON pv.CandidateID = c.CandidateID
        GROUP BY e.ElectionYear, d.DistrictName, s.FormalVotes
        HAVING s.FormalVotes <> SUM(pv.Votes)""")
    gaps = cur.fetchall()
    print(f"\nCheck 1: {len(gaps)} district(s) where first preference booth totals "
          f"differ from the VEC headline")
    for year, name, theirs, ours in gaps[:15]:
        print(f"  {year} {name}: VEC says {theirs}, booths add to {ours} ({ours - theirs:+})")

    # CHECK 2: the 2CP count re-sorts the SAME formal votes into two piles,
    # so each district's 2CP total should be (almost) its formal vote.
    # Small gaps are normal (rechecks, pages updated at different times),
    # so we only flag gaps over 1%. A 37% gap means rows were double counted.
    cur.execute("""
        SELECT e.ElectionYear, d.DistrictName, s.FormalVotes, SUM(tv.Votes)
        FROM DISTRICT_STATS s
        JOIN ELECTIONS e ON e.ElectionID = s.ElectionID
        JOIN DISTRICTS d ON d.DistrictID = s.DistrictID
        JOIN CANDIDATES c ON c.ElectionID = s.ElectionID AND c.DistrictID = s.DistrictID
        JOIN TCP_VOTES tv ON tv.CandidateID = c.CandidateID
        GROUP BY e.ElectionYear, d.DistrictName, s.FormalVotes
        HAVING ABS(SUM(tv.Votes) - s.FormalVotes) > 0.01 * s.FormalVotes""")
    gaps = cur.fetchall()
    print(f"Check 2: {len(gaps)} district(s) where the 2CP total is more than 1% off "
          f"the formal vote")
    for year, name, formal, tcp in gaps[:15]:
        print(f"  {year} {name}: formal {formal}, 2CP adds to {tcp} ({tcp - formal:+})")

    # CHECK 3: seats where the DECLARED winner isn't the booth-2CP leader.
    # Expected to be rare (very close seats, like Pakenham 2022). It's why the
    # winner view prefers the declared result over the 2CP count.
    cur.execute("""
        SELECT e.ElectionYear, d.DistrictName, c.FullName, t.FullName
        FROM CANDIDATES c
        JOIN ELECTIONS e ON e.ElectionID = c.ElectionID
        JOIN DISTRICTS d ON d.DistrictID = c.DistrictID
        JOIN v_district_tcp t ON t.ElectionYear = e.ElectionYear AND t.DistrictID = c.DistrictID
        WHERE c.IsElected = TRUE
          AND t.Votes = (SELECT MAX(t2.Votes) FROM v_district_tcp t2
                         WHERE t2.ElectionYear = t.ElectionYear AND t2.DistrictID = t.DistrictID)
          AND t.CandidateID <> c.CandidateID""")
    flips = cur.fetchall()
    print(f"Check 3: {len(flips)} declared seat(s) where the official winner differs from the booth 2CP leader")
    for year, name, declared, tcp_leader in flips:
        print(f"  {year} {name}: declared {declared}, booth 2CP had {tcp_leader} ahead")
    cur.execute("SELECT e.ElectionYear, SUM(c.IsElected) FROM CANDIDATES c "
                "JOIN ELECTIONS e ON e.ElectionID = c.ElectionID GROUP BY e.ElectionYear")
    print("Declared seats: " + ", ".join(f"{y} {int(n or 0)}" for y, n in cur.fetchall()))

    # And which districts have no 2CP at all (VEC hasn't published it yet).
    cur.execute("""
        SELECT e.ElectionYear, d.DistrictName
        FROM DISTRICT_STATS s
        JOIN ELECTIONS e ON e.ElectionID = s.ElectionID
        JOIN DISTRICTS d ON d.DistrictID = s.DistrictID
        WHERE NOT EXISTS (
          SELECT 1 FROM CANDIDATES c JOIN TCP_VOTES tv ON tv.CandidateID = c.CandidateID
          WHERE c.ElectionID = s.ElectionID AND c.DistrictID = s.DistrictID)
        ORDER BY e.ElectionYear, d.DistrictName""")
    none = cur.fetchall()
    if none:
        print(f"No 2CP yet ({len(none)}): " + ", ".join(f"{y} {n}" for y, n in none))


def main():
    parser = argparse.ArgumentParser(description="Load scraped VEC CSVs into MySQL")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=3306)
    parser.add_argument("--user", default="root")
    parser.add_argument("--database", default="vic_elections")
    parser.add_argument("--password", help="Leave this out to be asked (safer)")
    parser.add_argument("--final", type=int, action="append", default=[2022],
                        help="Years whose results are final (default: 2022). "
                             "Add --final 2026 once the VEC declares everything.")
    args = parser.parse_args()

    password = args.password if args.password is not None else getpass.getpass("MySQL password: ")
    conn = mysql.connector.connect(host=args.host, port=args.port, user=args.user,
                                   password=password, database=args.database)
    cur = conn.cursor()
    party_map = load_party_map()

    try:
        for folder in sorted(p for p in RAW_DIR.iterdir() if p.is_dir()):
            load_year(cur, int(folder.name), set(args.final), party_map)
        conn.commit()                 # everything worked: save it all
        print("\nCommitted.")
        sanity_check(cur)
    except Exception:
        conn.rollback()               # something broke: undo the lot
        print("\n! Load failed, nothing was saved. Error below:")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
