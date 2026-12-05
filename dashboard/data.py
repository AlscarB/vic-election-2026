"""
data.py
=======
Gets data for the dashboard, from one of two places:

  1. LIVE MODE (on your PC): straight from your MySQL database.
     Used when .streamlit/secrets.toml has a [mysql] section.

  2. SNAPSHOT MODE (online, e.g. Streamlit Community Cloud): from the CSV
     files in dashboard/snapshot/, made by export_snapshot.py.
     Used when there's no [mysql] section (the online host can't reach
     the MySQL on your PC, and it shouldn't be able to).

Either way, the rest of the app just calls  load("winners")  and gets a
pandas DataFrame back. It doesn't know or care where the data came from.

CACHING
  Streamlit re-runs the whole app script on every click. Without caching,
  every click would re-query MySQL (the booth swing view alone takes ~1s).
  @st.cache_data remembers each result for 10 minutes (ttl=600), so the
  first load is slow-ish and every click after that is instant.
"""

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from queries import QUERIES

HERE = Path(__file__).resolve().parent
SNAPSHOT_DIR = HERE / "snapshot"
GEOJSON = HERE / "assets" / "districts.geojson"


def _mysql_settings():
    """The [mysql] section of .streamlit/secrets.toml, or None if there isn't one.
    st.secrets raises an error if no secrets file exists at all, so catch that."""
    try:
        return st.secrets["mysql"]
    except Exception:
        return None


def data_mode() -> str:
    """'live' if we can use MySQL, otherwise 'snapshot'."""
    return "live" if _mysql_settings() else "snapshot"


@st.cache_resource
def _engine():
    """One SQLAlchemy 'engine' (a reusable pool of database connections)
    for the whole app. cache_resource (not cache_data) because a connection
    pool is a live object to share, not data to copy."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    s = _mysql_settings()
    # URL.create handles special characters in the password safely
    # (building the URL by hand would break on a password like 'p@ss:w/rd').
    url = URL.create(
        "mysql+mysqlconnector",
        username=s["user"],
        password=s["password"],
        host=s.get("host", "localhost"),
        port=int(s.get("port", 3306)),
        database=s.get("database", "vic_elections"),
    )
    return create_engine(url, pool_pre_ping=True)   # pre_ping: reconnect if MySQL restarted


@st.cache_data(ttl=600, show_spinner="Loading results...")
def load(name: str, optional: bool = False) -> pd.DataFrame | None:
    """Return one named query's results (names are the keys in queries.py).

    optional=True: return None instead of stopping the app if the data isn't
    there. Used for the Census (Batch 4) data, so the election dashboard
    still works before 04_census.sql and build_census.py have been run.
    """
    if data_mode() == "live":
        try:
            return pd.read_sql(QUERIES[name], _engine())
        except Exception:
            if optional:
                return None
            raise
    path = SNAPSHOT_DIR / f"{name}.csv"
    if not path.exists():
        if optional:
            return None
        st.error(f"No database connection and no snapshot file {path.name}. "
                 "See the README: set up .streamlit/secrets.toml, or run export_snapshot.py.")
        st.stop()
    return pd.read_csv(path)


@st.cache_data
def load_geojson() -> dict:
    """The simplified district boundaries for the map (0.9 MB, loaded once)."""
    return json.loads(GEOJSON.read_text(encoding="utf-8"))
