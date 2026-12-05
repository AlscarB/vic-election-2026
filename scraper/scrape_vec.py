"""
scrape_vec.py
=============
Downloads Victorian Electoral Commission (VEC) lower house results and
saves them as tidy CSV files, ready for load_data.py to put into MySQL.

WHY A SCRAPER?
  The VEC publishes results as web pages (one set of pages per district),
  not as one big CSV. So this script visits each page, reads the HTML
  tables, and writes the numbers out as CSV.

WHAT IT VISITS, PER ELECTION:
  1. The election's index page        -> list of all 88 district pages
  2. Each district page               -> enrolment/formal/informal figures,
                                         candidate list + parties, and links to:
  3. "Results by voting centre" page  -> first preference votes per booth
  4. "2CP results by voting centre"   -> two-candidate-preferred votes per booth
     (2CP / TCP = the final head-to-head between the top two candidates
      after preferences are distributed)

WHAT IT WRITES (in data/raw/<year>/):
  districts.csv     one row per district (enrolment, formal, informal)
  candidates.csv    one row per candidate (name, party, ballot position)
  centres.csv       one row per voting centre (type, informal, total polled)
  primary_votes.csv one row per centre x candidate (first preference votes)
  tcp_votes.csv     one row per centre x candidate (2CP votes)

POLITENESS:
  - Waits --delay seconds between requests (default 1s) so we don't
    hammer the VEC's website.
  - Caches every page it downloads in data/cache/, so re-running is
    instant and doesn't hit the VEC again. Use --refresh to re-download
    (you'll want that when the 2026 results become final).

HOW TO RUN (from the project folder):
  python scraper/scrape_vec.py --only "Albert Park"   # quick test, 1 district
  python scraper/scrape_vec.py                        # everything (~10 min)
  python scraper/scrape_vec.py --election 2026 --refresh   # re-pull 2026
"""

import argparse
import csv
import re
import sys
import time
from itertools import combinations   # tries groups of subtotal rows (see parse_centre_table)
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# CONFIG
# The "index" page for each election is the page that links to every
# district's results page. These are the only URLs hardcoded in the script;
# everything else is discovered by following links.
# ---------------------------------------------------------------------------
ELECTION_INDEX_URLS = {
    2022: "https://www.vec.vic.gov.au/results/state-election-results/"
          "2022-state-election-results/results-summary",
    2026: "https://www.vec.vic.gov.au/results/2026-results/district-election-page",
}

# Identify ourselves honestly in the request headers.
HEADERS = {"User-Agent": "vic-election-analysis student project (Python requests)"}

# Folder layout, relative to the project root (one level up from this file).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_ROOT / "data" / "cache"
RAW_DIR = PROJECT_ROOT / "data" / "raw"


# ===========================================================================
# 1. DOWNLOADING (with a cache)
# ===========================================================================
def cache_path_for(url: str) -> Path:
    """Turn a URL into a safe file name inside data/cache/.

    e.g. https://www.vec.vic.gov.au/results/.../albert-park-district-results
      -> data/cache/results_..._albert_park_district_results.html
    We lowercase it because the VEC's links mix upper and lower case
    for the same page (e.g. 'Albert-Park-District-results').
    """
    name = re.sub(r"^https?://[^/]+/", "", url.lower())   # drop the domain
    name = re.sub(r"[^a-z0-9]+", "_", name).strip("_")    # unsafe chars -> _
    # Keep only the last 120 characters (still unique: that part holds the
    # district name and page type). Windows refuses file paths longer than
    # 260 characters by default, so long names here would break on Windows.
    return CACHE_DIR / (name[-120:] + ".html")


def fetch(url: str, refresh: bool, delay: float) -> str | None:
    """Return the HTML of a page, from the cache if we already have it.

    Returns None if the page can't be downloaded (e.g. a 404), so the
    caller can skip it and carry on instead of crashing the whole run.
    """
    path = cache_path_for(url)
    if path.exists() and not refresh:
        return path.read_text(encoding="utf-8")

    # Try up to 3 times, because a single network hiccup shouldn't kill
    # a 10 minute scrape.
    for attempt in range(1, 4):
        try:
            time.sleep(delay)                     # be polite to the VEC
            resp = requests.get(url, headers=HEADERS, timeout=30)
            if resp.status_code == 404:
                print(f"    ! 404 Not Found: {url}")
                return None
            resp.raise_for_status()               # error on 500s etc.
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(resp.text, encoding="utf-8")
            return resp.text
        except requests.RequestException as err:
            print(f"    ! attempt {attempt} failed for {url}: {err}")
    return None


# ===========================================================================
# 2. SMALL HELPERS
# ===========================================================================
def clean(text: str) -> str:
    """Collapse all whitespace (newlines, tabs, double spaces) to single spaces."""
    return re.sub(r"\s+", " ", text or "").strip()


def to_int(text: str) -> int | None:
    """'1,567' -> 1567.  '' or '5.87%' -> None (not a whole number)."""
    text = clean(text)
    if not re.fullmatch(r"-?[\d,]+", text):
        return None
    return int(text.replace(",", ""))


def name_key(name: str) -> str:
    """Matching key for a candidate name: UPPERCASE letters and digits only.

    WHY: the VEC writes the same name differently on different pages:
      'McKEEMAN' vs 'MCKEEMAN'          (capitals)
      'MATTHEWS-WARD' vs 'MATTHEWS‑WARD' (normal hyphen vs non-breaking
                                         hyphen, a different character
                                         that looks identical)
      'MATTHEWS-<line break>WARD'        (name split over two lines)
    Throwing away everything except letters and digits makes all of
    those the same key: 'MATTHEWSWARDKATHLEEN'.
    isalnum() keeps accented letters too (e.g. 'É'), unlike [A-Z].
    """
    return "".join(ch for ch in name.upper() if ch.isalnum())


def main_content(soup: BeautifulSoup):
    """The VEC pages repeat their navigation menu twice. Scoping our search
    to <main> (when it exists) stops us picking up stray menu links."""
    return soup.find("main") or soup


def expand_row(tr) -> list:
    """Return a row's cells as a list, repeating any cell that spans
    several columns (colspan="2" etc.), so column positions line up
    with the data rows underneath."""
    cells = []
    for cell in tr.find_all(["th", "td"]):
        span = int(cell.get("colspan", 1) or 1)
        cells.extend([cell] * span)
    return cells


# ===========================================================================
# 3. PARSING EACH TYPE OF PAGE
# ===========================================================================
def parse_index(html: str, base_url: str) -> list[str]:
    """Find every district results link on an election's index page."""
    soup = BeautifulSoup(html, "lxml")
    links, seen = [], set()
    for a in main_content(soup).find_all("a", href=True):
        href = urljoin(base_url, a["href"])
        low = href.lower().rstrip("/")
        # District pages look like .../results-by-district/<name>-district-results
        if "/results-by-district/" in low and low.endswith("-district-results"):
            if low not in seen:                    # the page lists some twice
                seen.add(low)
                links.append(href)
    return links


def parse_district_page(html: str, page_url: str) -> dict:
    """Pull the district name, vote counts, candidate list and the links to
    the two voting-centre pages from a district results page."""
    soup = BeautifulSoup(html, "lxml")
    main = main_content(soup)

    # --- District name, from the big heading: "Albert Park District results"
    h1 = clean(main.find("h1").get_text()) if main.find("h1") else ""
    district = re.sub(r"\s*district results\s*$", "", h1, flags=re.I).strip()

    # --- Enrolment / formal / informal.
    # These aren't in a table, they're label: value text. 2022 says
    # "Total enrolment as at close of rolls:", 2026 says "Total enrolled voters:".
    text = clean(main.get_text(" "))

    def grab(pattern):
        m = re.search(pattern + r"\s*:?\s*([\d,]+)", text, flags=re.I)
        return int(m.group(1).replace(",", "")) if m else None

    stats = {
        "enrolment": grab(r"(?:Total enrolment as at close of rolls|Total enrolled voters)"),
        "formal_votes": grab(r"Formal votes"),
        "informal_votes": grab(r"Informal votes"),
    }

    # --- Candidates and their parties, from the "First preference" table,
    # which has columns: Candidate | Party | 1st pref. votes | % votes
    parties = {}
    for table in main.find_all("table"):
        header = [clean(c.get_text()).lower() for c in expand_row(table.find("tr"))]
        # The final distribution table ALSO starts "Candidate | Party", so skip it here.
        if header[:2] == ["candidate", "party"] and "after distribution" not in " ".join(header):
            for tr in table.find_all("tr")[1:]:
                cells = [clean(c.get_text()) for c in tr.find_all(["td", "th"])]
                if len(cells) >= 2 and cells[0]:
                    # key -> (official spelling, party). Blank party = independent.
                    # We keep this spelling and use it on BOTH vote pages, so
                    # one candidate always has exactly one name in the CSVs.
                    parties[name_key(cells[0])] = (cells[0], cells[1])
            break

    # --- OFFICIAL result, once the seat is declared.
    # IMPORTANT: the booth-by-booth 2CP count is only an EARLY INDICATOR. The
    # official result is the full distribution of preferences, and they can
    # disagree in close seats (Pakenham 2022: the 2CP count had the Liberal
    # ahead, the distribution elected Labor's Emma Vulin by 307 votes).
    # So we also read:
    #   * the "Elected member" line (only there once the seat is declared)
    #   * the final "Votes after distribution" table (Candidate | Party | Votes | %)
    elected_key = None
    m = re.search(r"(?:Elected member|Successful candidate|Elected candidate)\s*:?\s*(.{0,120})",
                  text, flags=re.I)
    if m and parties:
        after = name_key(m.group(1))            # the text just after the label
        # Whichever candidate's name appears FIRST after the label is the winner.
        # Earliest position wins; if two names start at the same spot
        # ("SMITH, Jo" inside "SMITH, John") the LONGER name wins.
        hits = [(after.find(k), -len(k), k) for k in parties if k and after.find(k) != -1]
        if hits:
            elected_key = min(hits)[2]

    final_votes = {}                            # name_key -> votes after distribution
    for table in main.find_all("table"):
        if "after distribution" not in clean(table.get_text()).lower():
            continue
        for tr in table.find_all("tr")[1:]:
            cells = [clean(c.get_text()) for c in tr.find_all(["td", "th"])]
            nums = [to_int(c) for c in cells]
            if cells and cells[0] and any(n is not None for n in nums[1:]):
                # Votes = the first whole number after the name (the % has a % sign).
                final_votes[name_key(cells[0])] = next(n for n in nums[1:] if n is not None)
        break

    # --- Links to the two voting-centre pages.
    primary_url = tcp_url = None
    for a in main.find_all("a", href=True):
        low = a["href"].lower()
        if "by-voting-centre" in low:
            if "2cp" in low:
                tcp_url = urljoin(page_url, a["href"])
            else:
                primary_url = urljoin(page_url, a["href"])

    return {"district": district, **stats, "parties": parties,
            "elected_key": elected_key, "final_votes": final_votes,
            "primary_url": primary_url, "tcp_url": tcp_url}


# Row labels that are NOT a physical booth. We map them to a CentreType.
SUMMARY_ROWS = {
    "absent votes": "Absent",
    "early votes": "Early",
    "postal votes": "Postal",
    "provisional votes": "Provisional",
    "marked as voted votes": "Marked As Voted",
}
# The real VEC table layout (checked against the live pages):
#
#   Total first preference votes   <- GRAND TOTAL, at the TOP. Used for checking only.
#   Percentage of formal vote...   <- percentages, skipped
#   Ordinary votes                 <- section heading (blank cells, skipped automatically)
#     Bridport, Ferrars, ...       <- booths            -> STORED
#   Ordinary votes total           <- section SUBTOTAL  -> skipped (would double count)
#   Early voting centres           <- section heading
#     Albert Park - EVC 1, ...     <- early centres     -> STORED  (2026 only)
#   Early votes total              <- subtotal: skipped in 2026, BUT in 2022 this
#                                     section has no rows of its own, so this row is
#                                     the ONLY place early votes appear -> STORED
#                                     as "Early votes"
#   Declaration votes              <- section heading
#     Absent / Postal / ...        <- STORED
#   Declaration votes total        <- subtotal, skipped
SKIP_PREFIXES = ("percentage of formal vote",)


def centre_type(label: str) -> str:
    """Work out what kind of 'voting centre' a row is."""
    low = label.lower()
    if low in SUMMARY_ROWS:
        return SUMMARY_ROWS[low]
    if re.search(r"\bMEVC\b", label):        # 2026: Mobile Early Voting Centre
        return "Mobile Early"
    if re.search(r"\bEVC\b", label):         # 2026: e.g. "Melbourne - EVC 1"
        return "Early"
    if "early" in low:                       # 2026: "Other early votes"
        return "Early"
    if low.endswith(" votes"):               # any other summary line we haven't seen
        return "Other"
    return "Election Day"                    # a normal booth, e.g. "Bridport"


def parse_centre_table(html: str, known_parties: dict) -> dict | None:
    """Parse a 'results by voting centre' page (first preference OR 2CP).

    The table looks like this (2026 style, one header row):
        |            | NAME A Party | NAME B Party | ... | Informal votes | Total votes polled |
        | Bridport   |     91       |     258      | ... |       40       |       1,188        |
    2022 has two header rows (names on row 1, parties on row 2).
    The 2CP version has an extra 'Mis-sorts' column before Informal.

    Returns {'candidates': [(name, party), ...], 'rows': [...], 'total_row': [...]}
    """
    soup = BeautifulSoup(html, "lxml")
    main = main_content(soup)

    # Find the right table: the one with a "Total votes polled" column.
    table = next((t for t in main.find_all("table")
                  if "total votes polled" in clean(t.get_text()).lower()), None)
    if table is None:
        return None

    all_rows = [expand_row(tr) for tr in table.find_all("tr")]

    # Split header rows from data rows: a data row is one whose cells after
    # the first are (nearly) all whole numbers.
    def is_data(cells):
        nums = [to_int(c.get_text()) for c in cells[1:]]
        return len(cells) > 2 and sum(n is not None for n in nums) >= len(nums) - 1

    header_rows = []
    for cells in all_rows:
        if is_data(cells):
            break
        header_rows.append(cells)
    data_rows = [r for r in all_rows if is_data(r)]
    if not data_rows:
        return None
    width = len(data_rows[0])

    # Find which columns belong to candidates.
    # Method: a header cell is a candidate if it looks like "SURNAME, Given".
    # We pull the name out of the cell (the first line of text), and the
    # party is whatever's left, or comes from the district page's table.
    candidates = []                          # list of (col_index, name, party)
    for hrow in header_rows:
        if len(hrow) != width:
            continue                         # can't trust alignment, skip it
        found = []
        for i, cell in enumerate(hrow):
            if i == 0:
                continue                     # first column is the centre name
            pieces = list(cell.stripped_strings)
            full = clean(" ".join(pieces))
            # Match against the known candidate list first (most reliable).
            # Take the LONGEST match, so "SMITH, Jo" can't grab "SMITH, John"'s column.
            hits = [k for k in known_parties if name_key(full).startswith(k)]
            match = max(hits, key=len) if hits else None
            if match:
                name, party = known_parties[match]    # district page's spelling
                found.append((i, name, party))
            elif "," in full and not full.lower().startswith(("informal", "total")):
                # Fallback if the district page didn't give us a list.
                # If we DID have a list, this header is a mystery, so say so.
                if known_parties:
                    print(f"    ! column header '{full}' doesn't match any candidate "
                          f"on the district page, guessing its name")
                name = clean(pieces[0]) if len(pieces) > 1 else full
                party = clean(" ".join(pieces[1:])) if len(pieces) > 1 else ""
                found.append((i, name, party))
        if found:
            candidates = found
            break

    if not candidates:
        return None

    # Pull the votes out of every data row (see the layout diagram above SKIP_PREFIXES).
    rows, total_row = [], None
    subtotals = []           # "... total" rows, set aside for now (decided below)
    rows_in_section = 0      # real rows seen since the last subtotal (backup rule only)
    for cells in data_rows:
        label = clean(cells[0].get_text())
        low = label.lower()
        if not label or low.startswith(SKIP_PREFIXES):
            continue
        values = [to_int(c.get_text()) or 0 for c in cells]
        record = {
            "label": label,
            "votes": {name: values[i] for i, name, _ in candidates},
            # Informal and Total are always the last two columns.
            "informal": values[-2],
            "total": values[-1],
        }

        # GRAND TOTAL: "Total first preference votes", or just "Total".
        # Never stored (it's the sum of everything); kept for check_totals().
        if low.startswith("total"):
            total_row = record
            continue

        # SECTION SUBTOTAL: "Ordinary votes total", "Early votes total", ...
        # Don't decide yet. Rename it (drop the word "total") and set it aside.
        # 'section_empty' remembers whether any rows came before it, for the
        # backup rule further down.
        if low.endswith(" total"):
            record["label"] = re.sub(r"\s+total$", "", label, flags=re.I)
            record["type"] = centre_type(record["label"])
            record["section_empty"] = rows_in_section == 0
            subtotals.append(record)
            rows_in_section = 0          # next section starts fresh
            continue

        # A normal row: a booth, early centre, or postal/absent/etc. line.
        record["type"] = centre_type(label)
        rows.append(record)
        rows_in_section += 1

    # ---- Which subtotals are real data? Let the VEC's own total decide.
    # Most subtotals just repeat rows we already have (storing them would
    # double count). But sometimes a subtotal is the ONLY place those votes
    # appear (2022 first preferences: "Early votes total", no early rows).
    #
    # MAIN RULE (works whatever order the rows are in):
    #   missing = grand total - sum of the normal rows, per candidate.
    #   If nothing's missing, every subtotal was a repeat: drop them all.
    #   If something IS missing, find the subtotal row(s) that add up to
    #   exactly the missing amount, and keep only those.
    names = [n for _, n, _ in candidates]
    if total_row:
        missing = [total_row["votes"][n] - sum(r["votes"][n] for r in rows) for n in names]
        if any(missing):
            for size in range(1, len(subtotals) + 1):
                match = next((combo for combo in combinations(subtotals, size)
                              if [sum(r["votes"][n] for r in combo) for n in names] == missing),
                             None)
                if match:
                    rows.extend(match)
                    break
            # If nothing matched, check_totals() will print a warning.
    else:
        # BACKUP RULE (no grand total to check against): keep a subtotal only
        # if its section had no rows of its own.
        rows.extend(r for r in subtotals if r["section_empty"])

    return {"candidates": [(n, p) for _, n, p in candidates],
            "rows": rows, "total_row": total_row}


def check_totals(parsed: dict, what: str, district: str):
    """Sanity check: do the booth rows add up to the VEC's own 'Total' row?
    If not, we've misread the table, so warn loudly."""
    if not parsed:
        return
    if not parsed["total_row"]:
        # Without a total row we can't check anything, and that must NEVER
        # happen silently (that's how a 2.2x double-count slipped through once).
        print(f"    ! {district} {what}: no grand total row found, can't check the sums")
        return
    for name, _ in parsed["candidates"]:
        ours = sum(r["votes"][name] for r in parsed["rows"])
        theirs = parsed["total_row"]["votes"][name]
        if ours != theirs:
            print(f"    ! {district} {what}: {name} rows sum to {ours}, VEC total says {theirs}")


# ===========================================================================
# 4. MAIN LOOP
# ===========================================================================
def scrape_election(year: int, args) -> None:
    index_url = ELECTION_INDEX_URLS[year]
    print(f"\n=== {year} election ===")
    html = fetch(index_url, args.refresh, args.delay)
    if html is None:
        print("  Couldn't load the index page, skipping this election.")
        return
    district_urls = parse_index(html, index_url)
    print(f"  Found {len(district_urls)} district pages (expect 88)")

    # Buckets for each output CSV.
    out = {k: [] for k in ("districts", "candidates", "centres", "primary_votes", "tcp_votes")}

    # --only "Albert Park" -> only keep URLs ending in albert-park-district-results.
    # We filter on the URL so we don't download the other 87 pages for nothing.
    if args.only:
        slug = re.sub(r"\s+", "-", args.only.strip().lower()) + "-district-results"
        district_urls = [u for u in district_urls if u.lower().rstrip("/").endswith("/" + slug)]
        if not district_urls:
            print(f"  No district called '{args.only}' in {year}")
            return

    for n, url in enumerate(district_urls, 1):
        dhtml = fetch(url, args.refresh, args.delay)
        if dhtml is None:
            continue
        d = parse_district_page(dhtml, url)
        name = d["district"]
        print(f"  [{n:>2}/{len(district_urls)}] {name}")

        out["districts"].append({
            "election_year": year, "district": name,
            "enrolment": d["enrolment"], "formal_votes": d["formal_votes"],
            "informal_votes": d["informal_votes"]})

        # --- First preferences by voting centre
        primary = None
        if d["primary_url"]:
            phtml = fetch(d["primary_url"], args.refresh, args.delay)
            primary = parse_centre_table(phtml, d["parties"]) if phtml else None
        if not primary:
            print("    ! no first preference voting centre table found")
            continue
        check_totals(primary, "first prefs", name)
        if d["parties"] and len(primary["candidates"]) != len(d["parties"]):
            print(f"    ! district page lists {len(d['parties'])} candidates but the "
                  f"voting centre table has {len(primary['candidates'])}")

        for pos, (cand, party) in enumerate(primary["candidates"], 1):
            key = name_key(cand)
            out["candidates"].append({
                "election_year": year, "district": name, "candidate": cand,
                "party": party, "ballot_position": pos,
                "is_elected": int(key == d["elected_key"]),       # 1 = declared winner
                "final_tcp_votes": d["final_votes"].get(key, "")})  # blank until declared
        if d["final_votes"] and len(d["final_votes"]) != 2:
            print(f"    ! final distribution table has {len(d['final_votes'])} candidates, expected 2")
        for r in primary["rows"]:
            out["centres"].append({
                "election_year": year, "district": name, "centre": r["label"],
                "centre_type": r["type"], "informal_votes": r["informal"],
                "total_votes_polled": r["total"]})
            for cand, votes in r["votes"].items():
                out["primary_votes"].append({
                    "election_year": year, "district": name, "centre": r["label"],
                    "candidate": cand, "votes": votes})

        # --- 2CP by voting centre (may not exist yet mid-count)
        tcp = None
        if d["tcp_url"]:
            thtml = fetch(d["tcp_url"], args.refresh, args.delay)
            tcp = parse_centre_table(thtml, d["parties"]) if thtml else None
        if not tcp:
            # Normal mid-count: when it's unclear which two candidates will
            # finish on top, the VEC pulls the 2CP figures until preferences
            # are distributed. Re-scrape later and they'll appear.
            print("    ! no 2CP table yet (VEC hasn't published one for this seat)")
            continue
        check_totals(tcp, "2CP", name)
        for r in tcp["rows"]:
            for cand, votes in r["votes"].items():
                out["tcp_votes"].append({
                    "election_year": year, "district": name, "centre": r["label"],
                    "centre_type": r["type"], "candidate": cand, "votes": votes})

    # --- Write the CSVs
    # A single-district test run (--only) goes to data/test/ so it can never
    # overwrite your full data/raw/ files with one district's worth of rows.
    folder = (RAW_DIR.parent / "test" if args.only else RAW_DIR) / str(year)
    folder.mkdir(parents=True, exist_ok=True)
    for key, rows in out.items():
        if not rows:
            continue
        with open(folder / f"{key}.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(f"  wrote {folder / (key + '.csv')}  ({len(rows)} rows)")


def main():
    parser = argparse.ArgumentParser(description="Scrape VEC lower house results to CSV")
    parser.add_argument("--election", type=int, action="append",
                        choices=sorted(ELECTION_INDEX_URLS),
                        help="Which election(s) to scrape. Default: all.")
    parser.add_argument("--only", help='Only scrape one district, e.g. --only "Albert Park"')
    parser.add_argument("--refresh", action="store_true",
                        help="Ignore the cache and re-download every page")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="Seconds to wait between requests (default 1)")
    args = parser.parse_args()

    for year in args.election or sorted(ELECTION_INDEX_URLS):
        scrape_election(year, args)
    where = "data/test" if args.only else "data/raw"
    print(f"\nDone. CSVs are in {where}/<year>/")


if __name__ == "__main__":
    sys.exit(main())
