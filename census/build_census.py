"""
build_census.py
===============
Rebuilds 2021 Census data on Victoria's NEW (2022) electoral districts,
the ones our election results use, then (optionally) loads it into MySQL.

THE PROBLEM
  The 2021 Census was published on the districts that existed in 2021.
  Victoria redrew its districts for the 2022 election: 9 abolished, 9 new,
  many others reshaped. So the Census can't be joined straight onto our
  results.

THE METHOD: build each new district from small areas
  1. The Census DataPack also has data for ~15,500 tiny areas called SA1s
     ("Statistical Area Level 1", a few hundred people each).
  2. Each SA1 is made of Mesh Blocks (city blocks of ~30-60 homes), and
     the ABS says which new district every Mesh Block is in.
  3. So we know where each SA1 falls. Most sit wholly inside one district.
     The few that straddle a boundary are split by where their people
     (or homes) actually are, using the Mesh Block population counts:
        an SA1 with 400 people, 320 of them in Mesh Blocks inside
        district X, sends 80% of its person counts to X.
  4. Add up the SA1s in each district.
  This is how the ABS builds its own district figures.

  WHY NOT THE QUICK METHOD? We first tried the ABS old-district -> new-
  district conversion file. Checked against the Parliament of Victoria
  Library's figures, it was spot on for unchanged districts but off by up
  to 7 points on % renting and 15% on median income for districts stitched
  together from several old ones. Too rough for comparing with swings.

  PEOPLE vs HOMES: person counts (age, birthplace, education...) are split
  by where PEOPLE live; household and dwelling counts (income, renting)
  by where the DWELLINGS are. Slightly more accurate than using one for both.

  MEDIANS can't be added up, so median age and median household income
  are rebuilt from the counts in each age / income band (see MEDIANS).

HOW TO RUN (from the project folder)
  1. Put these files in data/census_input/ :
       2021_GCP_all_for_VIC_short-header.zip   (Census DataPack, all geographies, VIC)
       MB_2021_AUST.xlsx                       (Mesh Block -> SA1)
       SED_2022_AUST.xlsx                      (Mesh Block -> 2022 district)
       Mesh_Block_Counts_2021.xlsx             (people and dwellings per Mesh Block)
  2. Build the CSV:            py census/build_census.py
  3. Build AND load to MySQL:  py census/build_census.py --load --user root
     (run database/04_census.sql first, so the table exists)

  The first run reads ~65 MB of Excel and takes a minute or two. It saves
  the SA1 -> district lookup to data/census/sa1_to_district.csv, and later
  runs reuse that (delete it to force a rebuild).

OUTPUT: data/census/census_district.csv (one row per district)

Census and ASGS data: (c) Commonwealth of Australia (ABS), CC BY 4.0.
"""

import argparse
import csv
import getpass
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

import openpyxl

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INPUT_DIR = PROJECT_ROOT / "data" / "census_input"
OUT_DIR = PROJECT_ROOT / "data" / "census"
OUT_CSV = OUT_DIR / "census_district.csv"
LOOKUP_CSV = OUT_DIR / "sa1_to_district.csv"

VIC = "2"   # Victoria's state code: every Victorian MB / SA1 code starts with 2

# ---------------------------------------------------------------------------
# WHICH CENSUS NUMBERS WE TAKE
# name -> (Census table, [columns to ADD together], weight)
#   weight "P" = split by where PEOPLE live, "D" = by where DWELLINGS are.
# Every one is a COUNT, so it can be split and added up.
# Tables: G01 person characteristics, G14 religion, G33 household income,
#         G37 home ownership/renting, G43 labour force, G49B qualifications
# ---------------------------------------------------------------------------
COUNTS = {
    # People
    "Population":       ("G01", ["Tot_P_P"], "P"),
    "Age20to34":        ("G01", ["Age_20_24_yr_P", "Age_25_34_yr_P"], "P"),
    "Age65Plus":        ("G01", ["Age_65_74_yr_P", "Age_75_84_yr_P", "Age_85ov_P"], "P"),
    "Age15Plus":        ("G01", ["Age_15_19_yr_P", "Age_20_24_yr_P", "Age_25_34_yr_P",
                                 "Age_35_44_yr_P", "Age_45_54_yr_P", "Age_55_64_yr_P",
                                 "Age_65_74_yr_P", "Age_75_84_yr_P", "Age_85ov_P"], "P"),
    # Birthplace and language. "Stated" = people who answered the question,
    # so % born overseas isn't dragged down by people who left it blank.
    "BornOverseas":     ("G01", ["Birthplace_Elsewhere_P"], "P"),
    "BirthplaceStated": ("G01", ["Birthplace_Australia_P", "Birthplace_Elsewhere_P"], "P"),
    "OtherLanguage":    ("G01", ["Lang_used_home_Oth_Lang_P"], "P"),
    "LanguageStated":   ("G01", ["Lang_used_home_Eng_only_P", "Lang_used_home_Oth_Lang_P"], "P"),
    # Education: bachelor degree or higher (bachelor + grad dip/cert + postgrad)
    "DegreeHolders":    ("G49B", ["P_BachDeg_Total", "P_GradDip_and_GradCert_Total",
                                  "P_PGrad_Deg_Total"], "P"),
    # Religion: "secular beliefs / other spiritual beliefs / no religious affiliation"
    "NoReligion":       ("G14", ["SB_OSB_NRA_Tot_P"], "P"),
    "ReligionTotal":    ("G14", ["Tot_P"], "P"),
    "ReligionNotStated": ("G14", ["Religious_affiliation_ns_P"], "P"),   # (optional question)
    # Housing (occupied private dwellings)
    "Dwellings":        ("G37", ["Total_Total"], "D"),
    "OwnedOutright":    ("G37", ["O_OR_Total"], "D"),
    "OwnedMortgage":    ("G37", ["O_MTG_Total"], "D"),
    "Renting":          ("G37", ["R_Tot_Total"], "D"),
    # Household income (weekly)
    "Households":       ("G33", ["Tot_Tot"], "D"),
    "IncomeNotStated":  ("G33", ["Partial_income_stated_Tot", "All_incomes_not_stated_Tot"], "D"),
    "LowIncomeHh":      ("G33", ["Negative_Nil_income_Tot", "HI_1_149_Tot", "HI_150_299_Tot",
                                 "HI_300_399_Tot", "HI_400_499_Tot", "HI_500_649_Tot"], "D"),   # under $650/wk
    "HighIncomeHh":     ("G33", ["HI_3000_3499_Tot", "HI_3500_3999_Tot", "HI_4000_more_Tot"], "D"),  # $3,000+/wk
    # Labour force
    "LabourForce":      ("G43", ["lfs_Tot_LF_P"], "P"),
    "Unemployed":       ("G43", ["lfs_Unmplyed_lookng_for_wrk_P"], "P"),
}

# ---------------------------------------------------------------------------
# MEDIANS: rebuilt from counts per age / income band ("grouped median")
# A median can't be split or added up, and averaging small-area medians is
# NOT the median of the whole district (we tried: up to 8% off). Instead we
# add up how many people are in each age band and households in each income
# band, then find the band holding the middle person/household and estimate
# where inside that band it falls (straight-line interpolation). The Census
# collects income in bands anyway, so this is how the ABS does it too.
# Each band: (Census column, lower edge, upper edge)
# ---------------------------------------------------------------------------
AGE_BANDS = ([(f"Age_yr_{a}_P", a, a + 1) for a in range(80)]             # single years 0-79
             + [(f"Age_yr_{a}_{a + 4}_P", a, a + 5) for a in range(80, 100, 5)]  # 80-84 ... 95-99
             + [("Age_yr_100_yr_over_P", 100, 105)])
INCOME_BANDS = [                      # weekly household income, $ (fully stated incomes only)
    ("Negative_Nil_income_Tot", -1, 1), ("HI_1_149_Tot", 1, 150), ("HI_150_299_Tot", 150, 300),
    ("HI_300_399_Tot", 300, 400), ("HI_400_499_Tot", 400, 500), ("HI_500_649_Tot", 500, 650),
    ("HI_650_799_Tot", 650, 800), ("HI_800_999_Tot", 800, 1000), ("HI_1000_1249_Tot", 1000, 1250),
    ("HI_1250_1499_Tot", 1250, 1500), ("HI_1500_1749_Tot", 1500, 1750), ("HI_1750_1999_Tot", 1750, 2000),
    ("HI_2000_2499_Tot", 2000, 2500), ("HI_2500_2999_Tot", 2500, 3000), ("HI_3000_3499_Tot", 3000, 3500),
    ("HI_3500_3999_Tot", 3500, 4000), ("HI_4000_more_Tot", 4000, 5000)]   # top band is open-ended
# name -> (bands, Census table(s), split weight)
MEDIANS = {
    "MedianAge":       (AGE_BANDS, ("G04A", "G04B"), "P"),
    "MedianHhdIncome": (INCOME_BANDS, ("G33",), "D"),
}


def grouped_median(bands: list, counts: list) -> float | None:
    """Median from counts per band. E.g. 1,000 households: the 500th sits in
    the band where the running total passes 500; if that band is $1,500-1,749
    and holds 200 households, 120 of which are needed to reach 500, the
    median is 1,500 + (120/200) x 250 = $1,650."""
    total = sum(counts)
    if total <= 0:
        return None
    half, running = total / 2, 0.0
    for (_, lo, hi), n in zip(bands, counts):
        if n > 0 and running + n >= half:
            return round(lo + (half - running) / n * (hi - lo), 1)
        running += n
    return None


# ===========================================================================
# 1. READING THE INPUT FILES
# ===========================================================================
def find_input(pattern: str) -> Path:
    hits = sorted(INPUT_DIR.glob(pattern))
    if not hits:
        sys.exit(f"Can't find {pattern} in {INPUT_DIR}. See the instructions at the top of this file.")
    return hits[0]


def excel_rows(path: Path, sheets=None, header_row: int = 1):
    """Yield each data row of an Excel sheet as a dict, reading in
    'read_only' (streaming) mode so a 35 MB file doesn't fill your RAM."""
    wb = openpyxl.load_workbook(path, read_only=True)
    for name in sheets or wb.sheetnames:
        rows = wb[name].iter_rows(values_only=True)
        for _ in range(header_row - 1):
            next(rows)                                  # skip the title rows above the header
        header = [str(h) if h is not None else "" for h in next(rows)]
        for r in rows:
            if r and r[0] is not None:
                yield dict(zip(header, r))
    wb.close()


def build_sa1_lookup() -> dict:
    """SA1 -> {district: (share of its people, share of its dwellings)}.

    Joins three ABS files on the Mesh Block code (MB_CODE_2021):
        MB -> SA1        (MB_2021_AUST.xlsx)
        MB -> district   (SED_2022_AUST.xlsx)
        MB -> people, dwellings  (Mesh_Block_Counts_2021.xlsx)
    """
    print("Reading Mesh Block -> SA1 ...")
    mb_sa1 = {str(r["MB_CODE_2021"]): str(r["SA1_CODE_2021"])
              for r in excel_rows(find_input("MB_2021_AUST*.xlsx"))
              if str(r["MB_CODE_2021"]).startswith(VIC)}

    print("Reading Mesh Block -> 2022 district ...")
    mb_district = {}
    for r in excel_rows(find_input("SED_2022_AUST*.xlsx")):
        mb = str(r["MB_CODE_2021"])
        name = str(r["SED_NAME_2022"])
        # Skip the non-places ("No usual address", "Migratory - Offshore - Shipping").
        if mb.startswith(VIC) and not name.startswith(("No usual address", "Migratory")):
            # 'Albert Park (Southern Metropolitan)' -> 'Albert Park'
            mb_district[mb] = name.rsplit(" (", 1)[0]

    print("Reading Mesh Block people and dwelling counts ...")
    counts_file = find_input("Mesh_Block_Counts_2021*.xlsx")
    vic_sheets = [s for s in openpyxl.load_workbook(counts_file, read_only=True).sheetnames
                  if s in ("Table 2", "Table 2.1")]           # Table 2 and 2.1 = Victoria
    mb_counts = {str(r["MB_CODE_2021"]): (float(r["Person"] or 0), float(r["Dwelling"] or 0))
                 for r in excel_rows(counts_file, vic_sheets, header_row=7)}

    # Add up people and dwellings per (SA1, district).
    people = defaultdict(lambda: defaultdict(float))
    dwellings = defaultdict(lambda: defaultdict(float))
    for mb, district in mb_district.items():
        sa1 = mb_sa1.get(mb)
        if sa1 is None:
            continue
        p, d = mb_counts.get(mb, (0.0, 0.0))
        people[sa1][district] += p
        dwellings[sa1][district] += d

    # Turn into shares. If an SA1 has no people (e.g. parkland) fall back to
    # its dwelling split, then to an even split, so nothing divides by zero.
    lookup = {}
    for sa1 in people:
        districts = people[sa1].keys()
        p_tot, d_tot = sum(people[sa1].values()), sum(dwellings[sa1].values())
        even = 1 / len(districts)
        lookup[sa1] = {
            dist: (people[sa1][dist] / p_tot if p_tot else (dwellings[sa1][dist] / d_tot if d_tot else even),
                   dwellings[sa1][dist] / d_tot if d_tot else (people[sa1][dist] / p_tot if p_tot else even))
            for dist in districts}
    return lookup


def load_or_build_lookup() -> dict:
    """Reuse the saved lookup if it exists (the Excel reading is the slow part)."""
    if LOOKUP_CSV.exists():
        print(f"Using saved lookup {LOOKUP_CSV.name} (delete it to rebuild)")
        lookup = defaultdict(dict)
        with open(LOOKUP_CSV, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                lookup[r["SA1_CODE_2021"]][r["District"]] = (float(r["PersonShare"]), float(r["DwellingShare"]))
        return lookup
    lookup = build_sa1_lookup()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOOKUP_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["SA1_CODE_2021", "District", "PersonShare", "DwellingShare"])
        for sa1, dists in sorted(lookup.items()):
            for dist, (ps, ds) in sorted(dists.items()):
                w.writerow([sa1, dist, round(ps, 6), round(ds, 6)])
    print(f"Saved {LOOKUP_CSV.name}")
    return lookup


def read_sa1_tables(tables: set) -> dict:
    """SA1-level Census tables straight from the DataPack zip.
    Returns {SA1 code: {column: value}} across all the tables asked for."""
    rows = defaultdict(dict)
    with zipfile.ZipFile(find_input("*GCP*VIC*.zip")) as z:
        for table in sorted(tables):
            name = next((n for n in z.namelist() if n.endswith(f"2021Census_{table}_VIC_SA1.csv")), None)
            if name is None:
                sys.exit(f"Table {table} for SA1s isn't in the DataPack zip. "
                         "Use the 'all geographies' VIC DataPack.")
            with z.open(name) as f:
                for r in csv.DictReader(line.decode("utf-8-sig") for line in f):
                    rows[r.pop("SA1_CODE_2021")].update(r)
    return rows


# ===========================================================================
# 2. BUILDING THE DISTRICTS
# ===========================================================================
def build() -> list[dict]:
    lookup = load_or_build_lookup()
    print("Reading SA1 Census tables from the DataPack ...")
    sa1_data = read_sa1_tables({t for t, _, _ in COUNTS.values()}
                               | {t for _, tables, _ in MEDIANS.values() for t in tables})

    totals = defaultdict(lambda: defaultdict(float))
    med = defaultdict(lambda: defaultdict(float))   # district -> (median, band) -> count
    split_people = defaultdict(float)     # people who came from SA1s we had to split
    unmatched = 0

    for sa1, data in sa1_data.items():
        shares = lookup.get(sa1)
        if not shares:
            # SA1s with no Mesh Block in a real district (e.g. "no usual address").
            unmatched += float(data.get("Tot_P_P") or 0)
            continue
        is_split = len(shares) > 1
        for dist, (p_share, d_share) in shares.items():
            given = {}
            for measure, (_, cols, weight) in COUNTS.items():
                share = p_share if weight == "P" else d_share
                given[measure] = share * sum(float(data[c] or 0) for c in cols)
                totals[dist][measure] += given[measure]
            if is_split:
                split_people[dist] += given["Population"]
            # Medians: add this SA1's share of every age / income band.
            for measure, (bands, _, weight) in MEDIANS.items():
                share = p_share if weight == "P" else d_share
                for col, _, _ in bands:
                    med[dist][(measure, col)] += share * float(data[col] or 0)

    out = []
    for dist in sorted(totals):
        t = totals[dist]
        row = {"DistrictName": dist}
        row.update({m: round(v, 1) for m, v in t.items()})
        for measure, (bands, _, _) in MEDIANS.items():
            row[measure] = grouped_median(bands, [med[dist][(measure, col)] for col, _, _ in bands])
        # How much of this district had to be estimated by splitting SA1s.
        row["SplitSharePct"] = round(100 * split_people[dist] / t["Population"], 1) if t["Population"] else 0
        out.append(row)
    print(f"Left out {unmatched:,.0f} people with no fixed district (e.g. no usual address)")
    return out


# ===========================================================================
# 3. OUTPUT
# ===========================================================================
def write_csv(rows: list[dict]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {OUT_CSV} ({len(rows)} districts)")


def load_mysql(rows: list[dict], args) -> None:
    """Replace the contents of CENSUS_DISTRICT with these rows (one transaction)."""
    import mysql.connector
    pw = args.password if args.password is not None else getpass.getpass("MySQL password: ")
    conn = mysql.connector.connect(host=args.host, port=args.port, user=args.user,
                                   password=pw, database="vic_elections")
    cur = conn.cursor()
    try:
        cur.execute("SELECT DistrictName, DistrictID FROM DISTRICTS")
        ids = dict(cur.fetchall())
        missing = [r["DistrictName"] for r in rows if r["DistrictName"] not in ids]
        if missing:
            raise ValueError(f"These Census districts aren't in DISTRICTS: {missing}")
        cols = [c for c in rows[0] if c != "DistrictName"]
        cur.execute("DELETE FROM CENSUS_DISTRICT")
        cur.executemany(
            f"INSERT INTO CENSUS_DISTRICT (DistrictID, {', '.join(cols)}) "
            f"VALUES (%s, {', '.join(['%s'] * len(cols))})",
            [(ids[r["DistrictName"]], *[r[c] for c in cols]) for r in rows])
        conn.commit()
        print(f"Loaded {len(rows)} rows into CENSUS_DISTRICT")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main():
    p = argparse.ArgumentParser(description="Rebuild 2021 Census data on the 2022 Victorian districts")
    p.add_argument("--load", action="store_true", help="Also load into MySQL (CENSUS_DISTRICT)")
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=3306)
    p.add_argument("--user", default="root")
    p.add_argument("--password", help="Leave out to be asked (safer)")
    args = p.parse_args()

    rows = build()
    print(f"Districts: {len(rows)} (expect 88) | Victorian population: "
          f"{sum(r['Population'] for r in rows):,.0f}")
    write_csv(rows)
    if args.load:
        load_mysql(rows, args)


if __name__ == "__main__":
    main()
