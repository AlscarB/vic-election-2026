# Victorian State Election 2026: results database and dashboard

An end-to-end data project on the 2026 Victorian state election (lower house, 88 districts):
**scraping** the official results, designing and loading a **MySQL** database, analysing swings with
**SQL**, joining in the **2021 Census**, and presenting it all in an interactive **Streamlit** dashboard
with maps.

> **2026 results are provisional.** The Victorian Electoral Commission (VEC) declares every seat by
> 19 December 2026. Figures below are from the count as at 4 December 2026 and will be refreshed.

**Live dashboard:** _link coming soon (Streamlit Community Cloud)_

![Dashboard overview](docs/screenshots/overview.png)

---

## Contents
- [What it does](#what-it-does)
- [Key findings](#key-findings-provisional)
- [How it works](#how-it-works)
- [Database design](#database-design)
- [How the data was checked](#how-the-data-was-checked)
- [Run it yourself (Windows)](#run-it-yourself-windows)
- [Project layout](#project-layout)
- [Limitations](#limitations)
- [How I built it with Claude](#how-i-built-it-with-claude)
- [Data sources and credits](#data-sources-and-credits)

---

## What it does

| Part | Tools | What it does |
|---|---|---|
| Scraper | Python, requests, BeautifulSoup | Reads ~530 VEC results pages for 2022 and 2026 and saves tidy CSVs |
| Database | MySQL 8 | 9 normalised tables + 19 views: totals, winners, swings, booth results, Census |
| Analysis | SQL | Swings, seats that changed hands, booth swings, Census correlations |
| Census join | Python, pandas | Rebuilds the 2021 Census on the new (2022) district boundaries |
| Dashboard | Streamlit, Plotly | 6 tabs, choropleth maps, region filter, seat-by-seat drill-down |

---

## Key findings (provisional)

From the count as at 4 December 2026, comparing with the 2022 election.

**A landslide to the Coalition, and a One Nation surge.**

| Party group | Primary vote 2022 | Primary vote 2026 | Swing |
|---|---|---|---|
| Coalition (Liberal + Nationals) | 34.38% | 35.70% | +1.32 |
| One Nation | 0.22% | 20.21% | +19.99 |
| Labor | 37.03% | 18.11% | **-18.92** |
| Greens | 11.50% | 14.72% | +3.22 |
| Independents | 5.44% | 3.49% | -1.95 |
| Other | 11.42% | 7.78% | -3.64 |

_Primary (first preference) vote across the 87 districts with results in both elections (see [Limitations](#limitations))._

- **Seats (2026, leading on the two-candidate-preferred count):** Coalition 70, Greens 7, Labor 4,
  One Nation 1. The VEC hasn't yet published a two-candidate-preferred count for the other 6 seats.
- **47 seats changed hands:** 41 Labor to Coalition, 4 Labor to Greens, 1 Labor to One Nation and
  1 Greens to Coalition. 34 were retained, and 7 can't be compared yet (6 with no 2CP count published,
  plus Narracan, which has no 2022 result).
- **Education is the strongest predictor of the One Nation swing.** Across districts, the swing to
  One Nation has a correlation of **r = -0.91** with the share of adults holding a bachelor degree:
  the fewer graduates, the bigger the swing. More high-income households (r = -0.78) and more renters
  (r = -0.53) also went with smaller One Nation swings.
- **The Greens vote follows young, renting, graduate areas:** r = +0.70 with the share aged 20 to 34,
  +0.69 with renting, +0.68 with degree holders.
- **More people voted early or by post:** early voting rose from 49.5% to 53.5% of votes and postal
  from 10.6% to 13.3%, while election-day voting fell from 34.8% to 31.4% (declaration votes are
  still being counted, so these will shift).

> **Areas, not people.** These correlations compare *districts*. "Districts with fewer graduates swung
> to One Nation" does **not** mean graduates didn't vote One Nation. Assuming it does is called the
> *ecological fallacy*.

![Demographics tab](docs/screenshots/demographics.png)

---

## How it works

```mermaid
flowchart LR
    VEC["VEC results pages<br/>(2022 + 2026)"] --> S["scraper/scrape_vec.py"]
    S --> CSV["data/raw/*.csv"]
    CSV --> L["loader/load_data.py"]
    L --> DB[("MySQL<br/>vic_elections")]
    ABS["ABS 2021 Census<br/>+ Mesh Block files"] --> C["census/build_census.py"]
    C --> DB
    DB --> V["SQL views<br/>(swings, winners, booths,<br/>Census correlations)"]
    V --> APP["Streamlit dashboard"]
    V --> SNAP["export_snapshot.py<br/>(CSV copy for the web)"]
    SNAP --> APP
    MAP["Vicmap district<br/>boundaries"] --> APP
```

1. **Scrape.** The VEC publishes results as web pages, not downloads, so the scraper follows links from
   each election's index page to every district, reads the HTML tables and writes CSVs. It caches every
   page (so re-runs don't hit the VEC again), waits 1 second between requests, and **checks every table
   against the VEC's own totals**, printing a warning if anything doesn't add up.
2. **Load.** One transaction per run: if anything fails, nothing is half-loaded. Re-running replaces a
   year's data, so refreshing the 2026 results is a re-scrape and re-load.
3. **Analyse.** All the maths lives in SQL views, so the dashboard and any ad hoc query use the same logic.
4. **Census.** The 2021 Census was published on the *old* district boundaries, so it's rebuilt on the
   new ones (see [How the data was checked](#how-the-data-was-checked)).
5. **Present.** The dashboard reads the views live from MySQL. For the online version it reads a CSV
   snapshot instead, because a public web app shouldn't connect to a database on my PC.

![Swing map](docs/screenshots/map-swing.png)

---

## Database design

```mermaid
erDiagram
    ELECTIONS ||--o{ CANDIDATES : has
    DISTRICTS ||--o{ CANDIDATES : "contested in"
    PARTIES |o--o{ CANDIDATES : endorses
    ELECTIONS ||--o{ VOTING_CENTRES : has
    DISTRICTS ||--o{ VOTING_CENTRES : contains
    VOTING_CENTRES ||--o{ PRIMARY_VOTES : records
    CANDIDATES ||--o{ PRIMARY_VOTES : receives
    VOTING_CENTRES ||--o{ TCP_VOTES : records
    CANDIDATES ||--o{ TCP_VOTES : receives
    ELECTIONS ||--o{ DISTRICT_STATS : has
    DISTRICTS ||--o{ DISTRICT_STATS : has
    DISTRICTS ||--o| CENSUS_DISTRICT : "profiled by"
```

Design decisions:

- **Votes are stored once, at booth level.** District and state totals are `SUM()`s in views, so a total
  can never disagree with the numbers behind it. Same for percentages: counts are stored, percentages
  are calculated.
- **Postal, early and absent votes are "centres" too,** so adding up every centre gives the exact
  district total.
- **Party groups** (Labor, Coalition, Greens, One Nation, Other) make swings meaningful: Liberal to
  Nationals isn't counted as a seat "changing hands".
- **Bridging tables** (`PRIMARY_VOTES`, `TCP_VOTES`) resolve the many-to-many between centres and
  candidates, with composite primary keys and `CASCADE` deletes.
- **CHECK constraints** (vote counts can't be negative, colours must be `#RRGGBB`, and so on), and
  `RESTRICT` deletes on everything that would orphan history.
- **Declared winner vs early count.** See the Pakenham story below.

The SQL is in [`database/`](database): `01_schema.sql` (tables and core views), `02_queries.sql`
(analysis views and example queries), `03_regions.sql`, `04_census.sql`.

---

## How the data was checked

Every stage has a check that runs automatically, and the trickiest parts were verified against
independent sources.

**Results**

| Check | Result |
|---|---|
| Booth rows vs the VEC's own total row, every table, both years | Match (the scraper warns on any gap) |
| Check 1: booth first preferences vs the VEC's district totals | 0 districts differ |
| Check 2: two-candidate-preferred (2CP) totals vs formal votes | Flags gaps over 1% (mostly 2026 counting lag) |
| Check 3: declared winner vs the early 2CP count leader | 2 seats in 2022: Pakenham and Shepparton (see below) |

**The Pakenham and Shepparton lesson.** My first design worked out each winner from the booth-by-booth
two-candidate-preferred (2CP) count. Checking the 2022 seat totals against the official result showed
Labor one seat short. The VEC says the 2CP count is only an early indication that doesn't decide the
outcome; the official result is the full distribution of preferences. A new automatic check found two
seats where they disagree:

| Seat | Early 2CP count | Official result | What went wrong |
|---|---|---|---|
| Pakenham 2022 | Liberal ahead by 90 votes | Labor's Emma Vulin elected by 307 | Right pair, wrong leader (extremely close seat) |
| Shepparton 2022 | Hammer (Liberal) v Sheed (Independent) | O'Keeffe (Nationals) beat Sheed 56.8% to 43.2% | Wrong pair: the count followed the wrong two candidates |

So the database now uses the **declared** winner and official margin wherever a seat has been declared,
and marks 2026 winners as **provisional** (leading the 2CP count) until the VEC declares them.

**Census: rebuilding it on the new boundaries.** The 2021 Census was published on Victoria's old
districts (9 abolished, 9 created and many redrawn since). I compared two ways of converting it,
checked against the Parliament of Victoria Library's figures (which use the new boundaries):

| Measure (12 test districts) | Method 1: ABS old-to-new district file | Method 2: rebuild from ~15,500 small areas |
|---|---|---|
| Population | off by up to 4.6% | **exact** |
| % of households renting | off by up to 7 points | **within 0.5 points** |
| Median household income | off by up to 15% | **within 1.5%** |

Method 2 builds each district from 15,478 Statistical Area Level 1 (SA1) blocks of a few hundred people,
splitting the few that straddle a boundary by where people actually live (using Mesh Block counts).
At most 4.9% of any district's population needed splitting. Medians are rebuilt from the age and
income band counts rather than averaged, which closely matched the ABS's own medians for unchanged districts.

**Other checks**
- The correlation formula is written by hand in SQL (MySQL has no `CORR()`). All 168 results were
  checked against NumPy: largest difference 0.0005 (rounding).
- Statewide Census totals are identical before and after conversion (no one lost or double counted).
- Every view runs under MySQL 8's strict `ONLY_FULL_GROUP_BY` mode.
- Before touching real data, each stage was tested on deliberately awkward fake data: renamed booths,
  a seat where independents swap, a seat with no 2CP published, and a Pakenham-style "flip".

---

## Run it yourself (Windows)

You need **Python 3.10+**, **MySQL 8** (Server + Workbench) and **Git**.

```powershell
git clone https://github.com/AlscarB/vic-election-2026.git
cd vic-election-2026
py -m pip install -r requirements.txt
```

**Quick look (no database):** the repo includes a snapshot, so this just works:
```powershell
py -m streamlit run dashboard/app.py
```

**Full pipeline:**

1. Scrape (about 10 minutes the first time, seconds after that):
   ```powershell
   py scraper/scrape_vec.py
   ```
2. In MySQL Workbench, run `database/01_schema.sql`.
3. Load the results (asks for your MySQL password):
   ```powershell
   py loader/load_data.py --user root
   ```
4. In Workbench, run `database/02_queries.sql`, then `database/03_regions.sql`, then `database/04_census.sql`.
5. Census (optional): download the four ABS files listed at the top of `census/build_census.py` into
   `data/census_input/`, then:
   ```powershell
   py census/build_census.py --load --user root
   ```
6. Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml`, add your MySQL password, and run
   the dashboard. It now reads live from MySQL.

**Refreshing 2026 results:** `py scraper/scrape_vec.py --election 2026 --refresh`, re-run the loader
(add `--final 2026` once every seat is declared), then `py dashboard/export_snapshot.py` for the web copy.

---

## Project layout

```
scraper/scrape_vec.py          VEC pages -> CSV (cached, polite, self-checking)
loader/load_data.py            CSV -> MySQL, with 3 automatic checks
loader/party_map.csv           Raw VEC party names -> clean name, group, colour
database/01_schema.sql         Tables, constraints, core views
database/02_queries.sql        Swing / seat / booth views + example queries
database/03_regions.sql        Upper house region for each district
database/04_census.sql         Census table, profile view, SQL correlations
census/build_census.py         2021 Census -> 2022 boundaries (SA1 + Mesh Block method)
dashboard/app.py               The Streamlit app
dashboard/queries.py           Every query the app runs
dashboard/data.py              Live MySQL or snapshot CSVs, cached
dashboard/style.py             Colour-blind-checked party colours, chart helpers
dashboard/export_snapshot.py   Views -> CSV for the online version
dashboard/assets/              Simplified district boundaries (0.9 MB GeoJSON)
data/raw/                      Scraped results (CSV)
data/census/                   Census rebuilt on the 2022 districts (CSV)
```

---

## Limitations

- **2026 results are provisional** until the VEC declares every seat (by 19 December 2026). Turnout
  and vote-method figures will rise as late postal and declaration votes are counted.
- **Narracan has no 2022 result** in this dataset. A candidate died during the campaign, so the seat
  went to a supplementary election in January 2023. It's excluded from every 2022 vs 2026 comparison.
- **Swing convention:** a party that didn't run in a seat last time counts as 0%, so its whole vote is
  swing. That's standard, and it explains One Nation's large swings.
- **Census is from 2021**, five years before this election, and the correlations describe areas, not
  individuals.
- **Booth swings** only cover booths with the same name in both elections; renamed or new booths
  aren't matched.
- **Lower house only.** The upper house uses multi-member regions and a different count.

---

## How I built it with Claude

I built this with Claude (Anthropic's AI assistant) as a pair programmer, working in the Claude app.

**How we split the work**
- **Me:** chose the project and its goals, made the design calls (MySQL, Streamlit, which measures to
  analyse), ran every script on the real data on my own machine, checked the dashboard, and reported
  each error back.
- **Claude:** proposed designs for me to approve before building, wrote and commented the code, and
  tested each batch on fake data (its sandbox couldn't reach the VEC or ABS websites, so the real data
  only ever ran on my PC).

We worked in five batches (scraper and database, SQL analysis, dashboard, Census, GitHub), each
starting with a design I approved.

**Bugs that real data caught**
1. **Capital letters.** The VEC wrote "Marked As Voted votes" on one page and "Marked as voted votes"
   on another. Python saw two centres; MySQL (case-insensitive) saw a duplicate. Fix: match names the
   way MySQL does.
2. **A hidden character.** One candidate's name used a non-breaking hyphen split across two lines, so
   the scraper saved her surname as "MATTHEWS‑" and her party as "WARD, Kathleen...". Fix: match names
   on letters and digits only.
3. **Double counting.** Every district came out about 2.2 times too big. The real tables have a grand
   total at the top and subtotals per section, which my first parser stored as booths. Fix: decide
   which subtotal rows are real data by checking them against the VEC's own total.
4. **MySQL strict mode.** Three views grouped by an expression, which MySQL 8's default
   `ONLY_FULL_GROUP_BY` mode rejects. Caught by testing in strict mode before shipping.
5. **Winners from the wrong count.** Pakenham and Shepparton (see [How the data was checked](#how-the-data-was-checked)):
   Cross-checking the 2022 seat totals against the official result showed Labor one seat short, and a
   new automatic check found the cause.
6. **The Census boundary mismatch** (also described above).

**What I learned**
- Real-world data is messier than any spec. Every one of those bugs only appeared on the real pages.
- Build checks into the pipeline, not just the final output: most of these were caught by an automatic
  check that printed a warning, not by me noticing a wrong number.
- Normalised design (store counts once, calculate everything else) made each fix a one-place change.
- Validate against an independent source wherever one exists.

---

## Data sources and credits

- **Election results:** © Victorian Electoral Commission, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
  <https://www.vec.vic.gov.au/results>
- **District boundaries:** Vicmap Admin, State Assembly Polygon 2022, © State of Victoria, CC BY 4.0
  (simplified for the web).
- **Census and geography:** 2021 Census DataPacks, ASGS Edition 3 allocation files and Mesh Block
  counts, © Commonwealth of Australia (Australian Bureau of Statistics), CC BY 4.0.
- **Validation figures:** Parliament of Victoria Library, Electorate data cards (2026).

This is an independent project, not affiliated with the VEC or any party. Code is under the
[MIT licence](LICENSE).
