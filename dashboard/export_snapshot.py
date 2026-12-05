"""
export_snapshot.py
==================
Copies every dashboard query's results from MySQL into CSV files in
dashboard/snapshot/, so the dashboard can run ONLINE without a database.

WHY: Streamlit Community Cloud (free hosting) can't reach the MySQL on your
PC, and you shouldn't open your database to the internet just for a demo.
So: MySQL stays the source of truth, and this script takes a "photo" of the
results for the online copy to read.

RUN IT (from the project folder), after loading new data:
    py dashboard/export_snapshot.py

It reads the same login as the dashboard, from .streamlit/secrets.toml.
Then commit the dashboard/snapshot/ folder to GitHub, and the online
dashboard updates.
"""

import sys
import tomllib                      # reads .toml files (built into Python 3.11+)
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.engine import URL

from queries import QUERIES        # the SAME queries the dashboard runs

HERE = Path(__file__).resolve().parent
SECRETS = HERE.parent / ".streamlit" / "secrets.toml"
OUT = HERE / "snapshot"


def main():
    if not SECRETS.exists():
        sys.exit(f"Can't find {SECRETS}. Copy secrets.toml.example to secrets.toml "
                 "and fill in your MySQL details first.")
    s = tomllib.loads(SECRETS.read_text(encoding="utf-8"))["mysql"]
    engine = create_engine(URL.create(
        "mysql+mysqlconnector", username=s["user"], password=s["password"],
        host=s.get("host", "localhost"), port=int(s.get("port", 3306)),
        database=s.get("database", "vic_elections")))

    OUT.mkdir(exist_ok=True)
    for name, sql in QUERIES.items():
        try:
            df = pd.read_sql(sql, engine)
        except Exception as err:
            # The Census queries fail if 04_census.sql hasn't been run yet.
            # Skip them; the dashboard hides the Census parts when they're missing.
            if name.startswith("census"):
                print(f"  {name:<18} skipped (Census not loaded yet)")
                (OUT / f"{name}.csv").unlink(missing_ok=True)
                continue
            raise err
        df.to_csv(OUT / f"{name}.csv", index=False)
        print(f"  {name:<18} {len(df):>7,} rows")
    print(f"\nSnapshot written to {OUT}")


if __name__ == "__main__":
    main()
