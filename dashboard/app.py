"""
app.py
======
Victorian state election 2026 dashboard (Legislative Assembly).

RUN IT (from the project folder):
    py -m streamlit run dashboard/app.py
Your browser opens at http://localhost:8501

HOW STREAMLIT WORKS (the one idea you need)
  This whole file runs top to bottom, and draws the page as it goes.
  Every time you click something, Streamlit runs the whole file AGAIN,
  with the widgets now returning their new values. So
      seat = st.selectbox("Seat", options)
  is just a variable holding whatever is currently picked, and everything
  below it uses that. Data loading is cached (see data.py), so re-running
  is fast.

PAGE LAYOUT
  Header + "provisional" banner + region filter, then 5 tabs:
    Overview | Map | Seat explorer | Booths | Demographics | How people voted
"""

import os

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from data import data_mode, load, load_geojson
from style import (GROUP_COLOURS, GROUP_ORDER, RETAINED_COLOUR, SEQUENTIAL_SCALE, SWING_SCALE,
                   TEXT, TEXT_MUTED, UNDETERMINED_COLOUR, YEAR_COLOURS, dumbbell, order_groups, tidy)

st.set_page_config(page_title="Victorian Election 2026", page_icon="🗳️", layout="wide")

# Map background. "carto-positron" is a light street map downloaded from the
# internet. Set the environment variable VIC_MAP_STYLE=white-bg to use a plain
# white background instead (works offline, e.g. demoing with no wifi).
MAP_STYLE = os.environ.get("VIC_MAP_STYLE", "carto-positron")


# =====================================================================
# HEADER, BANNER, REGION FILTER
# =====================================================================
st.title("Victorian state election 2026")
st.caption("Lower house (Legislative Assembly) results, compared with 2022. "
           "Data: Victorian Electoral Commission.")

# "Provisional" banner: shown while any loaded election isn't marked final.
elections = load("elections")
not_final = elections.loc[~elections["IsFinal"].astype(bool), "ElectionYear"].tolist()
if not_final:
    st.warning(f"**{', '.join(map(str, not_final))} results are provisional.** "
               "The VEC is still counting, so numbers will change until every seat is declared.",
               icon="⚠️")

# Region filter: applies to every tab. Empty = all regions.
districts = load("districts")
regions = sorted(districts["RegionName"].dropna().unique())
picked_regions = st.multiselect(
    "Filter by upper house region (leave empty for the whole state)", regions,
    placeholder="All regions")
in_scope = districts if not picked_regions else districts[districts["RegionName"].isin(picked_regions)]
SCOPE = set(in_scope["DistrictID"])          # DistrictIDs every tab should show


def scoped(df: pd.DataFrame) -> pd.DataFrame:
    """Keep only rows for districts in the current region filter."""
    return df[df["DistrictID"].isin(SCOPE)]


tab_overview, tab_map, tab_seat, tab_booths, tab_demo, tab_voting = st.tabs(
    ["Overview", "Map", "Seat explorer", "Booths", "Demographics", "How people voted"])

# Census data (Batch 4) is optional: None if it hasn't been loaded yet.
census = load("census_profile", optional=True)


# =====================================================================
# TAB 1: OVERVIEW
# =====================================================================
with tab_overview:
    winners = scoped(load("winners"))
    changes = scoped(load("seat_changes"))

    # --- Seat counts per party group, per year.
    # value_counts() counts how many seats each group won; unstack() turns
    # the years into columns (2022, 2026); fill_value=0 for "won none".
    seats = (winners.groupby(["PartyGroup", "ElectionYear"]).size()
             .unstack(fill_value=0).reindex(columns=[2022, 2026], fill_value=0))
    seats = seats.reindex(order_groups(seats.index))

    n_changed = int((changes["Status"] == "Changed hands").sum())
    # Two different kinds of "undetermined", counted separately so the
    # tiles add up:
    #   n_undet = 2026 seats with no 2CP count yet (genuinely not decided)
    #   n_no22  = seats with no 2022 result to compare with (Narracan: its
    #             2022 vote was moved to a supplementary election in 2023).
    #             These HAVE a 2026 winner, so they aren't "not yet decided".
    n_undet = int((changes["Status"] == "Undetermined (2026 2CP not published)").sum())
    n_no22 = int((changes["Status"] == "Undetermined (no 2022 result)").sum())
    no22_names = ", ".join(changes.loc[changes["Status"] == "Undetermined (no 2022 result)",
                                       "DistrictName"])

    # --- Headline numbers ("stat tiles"). delta_color="off": a party gaining
    # seats isn't "good" or "bad", so no green/red arrows.
    cols = st.columns(len(seats) + 2)
    for col, (group, row) in zip(cols, seats.iterrows()):
        tip = f"2022: {int(row[2022])} seats"
        if n_no22:
            tip += f" (2022 excludes {no22_names}, which has no 2022 result)"
        col.metric(f"{group} seats", int(row[2026]), delta=int(row[2026] - row[2022]),
                   delta_color="off", help=tip)
    cols[-2].metric("Seats that changed hands", n_changed)
    cols[-1].metric("Not yet decided", n_undet,
                    help="2026 seats where the VEC hasn't published a two-candidate-preferred (2CP) count yet.")

    left, right = st.columns(2)

    # --- Seats won, 2022 vs 2026 (dumbbell).
    with left:
        d = seats.reset_index().rename(columns={2022: "S22", 2026: "S26"})
        d["colour"] = d["PartyGroup"].map(GROUP_COLOURS)
        st.plotly_chart(dumbbell(d, "PartyGroup", "S22", "S26", "d", "Seats won", colour_col="colour"),
                        config={"displayModeBar": False})
        n_prov = int((winners["ElectionYear"].eq(2026)
                      & winners["WinnerSource"].str.startswith("Provisional")).sum())
        notes = []
        if n_prov:
            notes.append(f"{n_prov} winners are provisional (leading the 2CP count, not yet declared)")
        if n_undet:
            notes.append(f"{n_undet} seats still undetermined")
        if notes:
            st.caption("2026: " + "; ".join(notes) + ".")
        if n_no22:
            # Explains why the 2022 dots add up to 87, not 88.
            st.caption(f"2022: {no22_names} has no 2022 result (its vote was moved to a "
                       "supplementary election in January 2023), so 2022 totals cover 87 seats.")

    # --- Primary vote %, 2022 vs 2026, over districts that have BOTH years
    # (so Narracan, with no 2022 result, can't skew the comparison).
    with right:
        gp = scoped(load("group_primary"))
        both = set(gp.loc[gp.ElectionYear == 2022, "DistrictID"]) & set(gp.loc[gp.ElectionYear == 2026, "DistrictID"])
        gp = gp[gp["DistrictID"].isin(both)]
        totals = gp.groupby("ElectionYear")["Votes"].sum()               # formal votes per year
        pv = gp.groupby(["PartyGroup", "ElectionYear"])["Votes"].sum().unstack(fill_value=0)
        pv = (100 * pv / totals).reindex(columns=[2022, 2026], fill_value=0)
        pv = pv.reindex(order_groups(pv.index)).reset_index().rename(columns={2022: "P22", 2026: "P26"})
        pv["colour"] = pv["PartyGroup"].map(GROUP_COLOURS)
        st.plotly_chart(dumbbell(pv, "PartyGroup", "P22", "P26", ".1f", "Primary vote (%)", colour_col="colour"),
                        config={"displayModeBar": False})
        st.caption(f"Across the {len(both)} seats with results in both elections.")

    # --- Which way seats changed.
    st.subheader("Seats that changed hands")
    ch = changes[changes["Status"] == "Changed hands"]
    if ch.empty:
        st.info("No seats changed hands in this selection.")
    else:
        flows = (ch.assign(Change=ch["Group2022"] + " → " + ch["Group2026"])
                 .groupby("Change").size().sort_values(ascending=False).rename("Seats"))
        a, b = st.columns([1, 2])
        a.dataframe(flows, column_config={"Seats": st.column_config.NumberColumn(format="%d")})
        b.dataframe(
            ch[["DistrictName", "RegionName", "Winner2022", "Party2022", "Winner2026", "Party2026", "Margin2026"]]
            .sort_values("DistrictName"),
            hide_index=True,
            column_config={"DistrictName": "District", "RegionName": "Region",
                           "Margin2026": st.column_config.NumberColumn("2026 margin (pts)", format="%.2f")})


# =====================================================================
# TAB 2: MAP
# =====================================================================
with tab_map:
    geo = load_geojson()
    changes = scoped(load("seat_changes"))

    c1, c2, c3 = st.columns([2, 1, 1])
    mode = c1.segmented_control("Colour seats by",
                                ["2026 winner", "Changed hands", "Primary vote swing"],
                                default="2026 winner")
    mode = mode or "2026 winner"                 # if the user un-clicks everything
    melb = c3.toggle("Zoom to Melbourne", help="Inner-city seats are tiny at state zoom.")
    view = dict(center={"lat": -37.83, "lon": 145.0}, zoom=8.3) if melb else \
        dict(center={"lat": -36.9, "lon": 144.6}, zoom=5.4)

    m = changes.copy()
    m["Margin2026"] = m["Margin2026"].round(2)
    hover = {"RegionName": True, "Winner2026": True, "Party2026": True, "Margin2026": True,
             "Source2026": True, "Winner2022": True, "Party2022": True, "Status": True,
             "DistrictName": False}

    if mode == "Primary vote swing":
        sw = scoped(load("primary_swing"))
        group = c2.selectbox("Swing to", order_groups(sw["PartyGroup"]))
        m = m.merge(sw[sw.PartyGroup == group][["DistrictID", "Swing", "Pct2022", "Pct2026"]],
                    on="DistrictID", how="left")
        # Symmetric colour range around 0, so grey always means "no change"
        # and the same shade means the same size of swing either way.
        lim = max(1.0, float(m["Swing"].abs().max() or 1))
        fig = px.choropleth_map(
            m, geojson=geo, featureidkey="properties.district", locations="DistrictName",
            color="Swing", color_continuous_scale=SWING_SCALE, range_color=(-lim, lim),
            color_continuous_midpoint=0, hover_name="DistrictName",
            hover_data={**hover, "Pct2022": ":.1f", "Pct2026": ":.1f", "Swing": ":+.2f"},
            labels={"Swing": f"Swing to {group} (pts)"}, map_style=MAP_STYLE,
            opacity=0.85, **view)
        title = f"Primary vote swing to {group}, 2022 → 2026 (purple = gain, brown = loss)"
    else:
        if mode == "2026 winner":
            m["Colour"] = m["Group2026"].fillna("Undetermined")
            title = "Party group that won each seat in 2026"
        else:
            m["Colour"] = m["Group2026"].where(m["Status"] == "Changed hands",
                                               m["Status"].where(m["Status"].str.startswith("Undetermined"),
                                                                 "Retained"))
            m["Colour"] = m["Colour"].replace(r"^Undetermined.*", "Undetermined", regex=True)
            title = "Seats that changed hands, coloured by their new party group"
        cmap = {**GROUP_COLOURS, "Undetermined": UNDETERMINED_COLOUR, "Retained": RETAINED_COLOUR}
        present = [g for g in GROUP_ORDER + ["Retained", "Undetermined"] if g in set(m["Colour"])]
        fig = px.choropleth_map(
            m, geojson=geo, featureidkey="properties.district", locations="DistrictName",
            color="Colour", color_discrete_map=cmap, category_orders={"Colour": present},
            hover_name="DistrictName", hover_data=hover, map_style=MAP_STYLE,
            opacity=0.85, labels={"Colour": ""}, **view)

    # White outlines between districts (the "2px surface gap" between fills).
    fig.update_traces(marker_line_color="white", marker_line_width=0.8)
    fig.update_layout(title=dict(text=title, font=dict(size=15)), height=640,
                      margin=dict(l=0, r=0, t=50, b=0),
                      legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0, title=None))
    st.plotly_chart(fig, config={"scrollZoom": True, "displayModeBar": False})

    with st.expander("Show this map as a table"):
        cols = ["DistrictName", "RegionName", "Winner2026", "Party2026", "Margin2026", "Source2026",
                "Winner2022", "Party2022", "Status"] + (["Swing"] if "Swing" in m else [])
        st.dataframe(m[cols].sort_values("DistrictName"), hide_index=True)
    st.caption("Boundaries: Vicmap Admin, State Assembly Polygon 2022, © State of Victoria (CC BY 4.0), simplified.")


# =====================================================================
# TAB 3: SEAT EXPLORER
# =====================================================================
with tab_seat:
    names = in_scope.sort_values("DistrictName")
    seat = st.selectbox("Pick a district", names["DistrictName"])
    did = int(names.loc[names["DistrictName"] == seat, "DistrictID"].iloc[0])
    sc = load("seat_changes").query("DistrictID == @did").iloc[0]

    st.subheader(f"{seat}  ·  {sc['RegionName'] or ''}")
    st.markdown(f"**Status:** {sc['Status']}")

    # Winners as plain text (st.metric's big font cuts off long names).
    a, b = st.columns(2)
    for col, yr in ((a, 2022), (b, 2026)):
        if pd.notna(sc[f"Winner{yr}"]):
            # Declared = official result. Provisional = only leading the early 2CP count.
            source = sc[f"Source{yr}"]
            tag = "declared" if source == "Declared" else "provisional: leading the 2CP count, not yet declared"
            col.markdown(f"**{yr} winner:** {sc[f'Winner{yr}']} ({sc[f'Party{yr}']}) · *{tag}*  \n"
                         f"Margin: {sc[f'Margin{yr}']:.2f} points (winner's 2CP % minus 50)")
        else:
            col.markdown(f"**{yr} winner:** " + ("not decided yet" if yr == 2026 else "no result"))

    left, right = st.columns(2)

    # --- Primary vote by party group (dumbbell).
    with left:
        gp = load("group_primary").query("DistrictID == @did")
        wide = gp.pivot_table(index="PartyGroup", columns="ElectionYear", values="VotePct").reindex(
            columns=[2022, 2026])
        wide = wide.reindex(order_groups(wide.index)).fillna(0).reset_index()
        wide.columns = ["PartyGroup", "P22", "P26"]
        wide["colour"] = wide["PartyGroup"].map(GROUP_COLOURS)
        st.plotly_chart(dumbbell(wide, "PartyGroup", "P22", "P26", ".1f", "Primary vote (%)", colour_col="colour"),
                        config={"displayModeBar": False})

    # --- 2CP result per year: one 100% bar per year, split between the final two.
    with right:
        tcp = load("candidate_tcp").query("DistrictID == @did")
        if tcp.empty:
            st.info("No 2CP count published for this seat yet.")
        else:
            fig = go.Figure()
            for yr in sorted(tcp["ElectionYear"].unique()):
                for _, r in tcp[tcp.ElectionYear == yr].sort_values("VotePct", ascending=False).iterrows():
                    fig.add_trace(go.Bar(
                        y=[str(yr)], x=[r["VotePct"]], orientation="h",
                        marker=dict(color=GROUP_COLOURS.get(r["PartyGroup"], "#9E9E9E"),
                                    line=dict(color="white", width=2)),
                        text=f"{r['FullName']} ({r['Party']}) {r['VotePct']:.1f}%",
                        textposition="inside", insidetextanchor="middle",
                        textfont=dict(color="white", size=12), showlegend=False,
                        hovertemplate=f"{yr} · {r['FullName']} ({r['Party']}): "
                                      f"{r['VotePct']:.2f}% · {int(r['Votes']):,} votes<extra></extra>"))
            fig.update_layout(barmode="stack", title=dict(text="Two-candidate-preferred (%)", font=dict(size=15)))
            fig.add_vline(x=50, line_dash="dot", line_color=TEXT_MUTED)    # the 50% winning line
            fig.update_xaxes(range=[0, 100], ticksuffix="%")
            st.plotly_chart(tidy(fig, 260), config={"displayModeBar": False})

    # --- Candidates, both years.
    cand = load("candidate_primary").query("DistrictID == @did")
    c22, c26 = st.columns(2)
    for col, yr in ((c22, 2022), (c26, 2026)):
        t = cand[cand.ElectionYear == yr].sort_values("Votes", ascending=False)
        col.markdown(f"**{yr} candidates**")
        if t.empty:
            col.caption("No result.")
        else:
            col.dataframe(t[["FullName", "Party", "Votes", "VotePct"]], hide_index=True,
                          column_config={"FullName": "Candidate",
                                         "VotePct": st.column_config.ProgressColumn(
                                             "Primary %", format="%.1f%%", min_value=0, max_value=100)})

    # --- 2021 Census snapshot of this district, next to the Victorian figure.
    if census is not None and not census.query("DistrictID == @did").empty:
        cp = census.query("DistrictID == @did").iloc[0]
        vic = load("census_state", optional=True)
        st.markdown("**2021 Census snapshot** (rebuilt on the 2022 boundaries)")
        facts = [("Median household income", "MedianHhdIncome", "${:,.0f}/wk", None),
                 ("Median age", "MedianAge", "{:.0f}", None),
                 ("Bachelor degree or higher", "PctDegree", "{:.0f}%", "PctDegree"),
                 ("Born overseas", "PctBornOverseas", "{:.0f}%", "PctBornOverseas"),
                 ("Renting", "PctRenting", "{:.0f}%", "PctRenting"),
                 ("Aged 65+", "PctAge65Plus", "{:.0f}%", "PctAge65Plus")]
        cols = st.columns(len(facts))
        for col, (label, field, fmt, vic_field) in zip(cols, facts):
            delta = None
            if vic is not None and vic_field:
                diff = round(float(cp[field]) - float(vic.iloc[0][vic_field]), 1) + 0.0
                delta = f"{diff:+.1f} pts vs Vic"
            col.metric(label, fmt.format(cp[field]), delta=delta, delta_color="off")

    # --- Booth by booth (2026, then 2022 on request).
    st.markdown("**Booth by booth: primary vote % per party group**")
    booths = load("booth_group").query("DistrictID == @did")
    for yr in (2026, 2022):
        b = booths[booths.ElectionYear == yr]
        if b.empty:
            continue
        wide = b.pivot_table(index=["CentreName", "CentreType", "BoothFormal"],
                             columns="PartyGroup", values="VotePct").reset_index()
        wide = wide[["CentreName", "CentreType", "BoothFormal"] + order_groups(b["PartyGroup"])]
        table = lambda: st.dataframe(  # noqa: E731
            wide.sort_values("BoothFormal", ascending=False), hide_index=True,
            column_config={"CentreName": "Voting centre", "CentreType": "Type",
                           "BoothFormal": st.column_config.NumberColumn("Formal votes", format="%d"),
                           **{g: st.column_config.NumberColumn(g, format="%.1f") for g in GROUP_ORDER}})
        if yr == 2026:
            table()
        else:
            with st.expander("2022 booths"):
                table()


# =====================================================================
# TAB 4: BOOTHS
# =====================================================================
with tab_booths:
    bs = scoped(load("booth_swing"))
    st.markdown("Election day booths that exist in both elections (same district, same name), "
                "so each one compares the same neighbourhood's vote.")
    c1, c2, c3 = st.columns(3)
    group = c1.selectbox("Party group", order_groups(bs["PartyGroup"]), key="booth_group")
    direction = c2.segmented_control("Show swings", ["Toward", "Against"], default="Toward")
    min_votes = c3.slider("Minimum votes at the booth (2026)", 0, 2000, 300, step=50,
                          help="Tiny booths swing wildly on a handful of votes.")

    d = bs[(bs.PartyGroup == group) & (bs.Polled2026 >= min_votes)].copy()
    d = d.sort_values("Swing", ascending=(direction == "Against")).head(15)
    if d.empty:
        st.info("No booths match these filters.")
    else:
        d["Label"] = d["CentreName"] + " (" + d["DistrictName"] + ")"
        fig = go.Figure(go.Bar(
            x=d["Swing"], y=d["Label"], orientation="h",
            marker=dict(color=GROUP_COLOURS.get(group, "#9E9E9E"), cornerradius=4),
            text=d["Swing"].map("{:+.1f}".format), textposition="outside",
            textfont=dict(color=TEXT),
            customdata=d[["Pct2022", "Pct2026", "Polled2026"]].fillna(0),
            hovertemplate="%{y}<br>2022: %{customdata[0]:.1f}% → 2026: %{customdata[1]:.1f}%"
                          "<br>Swing: %{x:+.2f} pts · %{customdata[2]:,} votes<extra></extra>"))
        fig.update_yaxes(categoryorder="array", categoryarray=list(d["Label"])[::-1])
        fig.update_layout(title=dict(text=f"15 biggest booth swings {direction.lower()} {group} (points)",
                                     font=dict(size=15)))
        st.plotly_chart(tidy(fig, 520), config={"displayModeBar": False})
        st.dataframe(d[["DistrictName", "RegionName", "CentreName", "Polled2026", "Pct2022", "Pct2026", "Swing"]],
                     hide_index=True,
                     column_config={"Polled2026": st.column_config.NumberColumn("Votes 2026", format="%d")})


# =====================================================================
# TAB 5: DEMOGRAPHICS (2021 Census vs the swing)
# =====================================================================
with tab_demo:
    long = load("census_long", optional=True)
    corr = load("census_corr", optional=True)
    if census is None or long is None or corr is None:
        st.info("Census data isn't loaded yet. Run database/04_census.sql, then "
                "`py census/build_census.py --load`. See the README.")
    else:
        st.markdown(
            "How each district's 2021 Census profile lines up with its vote. "
            "The Census was rebuilt on the 2022 boundaries from ~15,500 small areas.")
        measures = sorted(long["Measure"].unique())
        c1, c2, c3 = st.columns(3)
        measure = c1.selectbox("Census measure", measures,
                               index=measures.index("% bachelor degree or higher")
                               if "% bachelor degree or higher" in measures else 0)
        group = c2.selectbox("Party group", order_groups(load("primary_swing")["PartyGroup"]),
                             key="demo_group")
        outcome = c3.segmented_control("Compare with", ["Swing", "Vote 2026"], default="Swing")
        outcome = outcome or "Swing"

        # --- Build one row per district: x = Census value, y = outcome.
        sw = load("primary_swing")
        y_col = "Swing" if outcome == "Swing" else "Pct2026"
        d = (long[long.Measure == measure][["DistrictID", "Value"]]
             .merge(sw[sw.PartyGroup == group][["DistrictID", "DistrictName", y_col]], on="DistrictID")
             .merge(load("seat_changes")[["DistrictID", "Group2026"]], on="DistrictID", how="left")
             .dropna(subset=["Value", y_col]))
        d = d[d["DistrictID"].isin(SCOPE)]
        d["Winner2026"] = d["Group2026"].fillna("Undetermined")

        left, right = st.columns([3, 2])
        with left:
            if len(d) < 3:
                st.info("Not enough districts in this selection to compare.")
            else:
                # r for exactly what's on screen (respects the region filter).
                r = float(np.corrcoef(d["Value"], d[y_col])[0, 1])
                strength = "weak" if abs(r) < 0.3 else "moderate" if abs(r) < 0.6 else "strong"
                direction = "rise together" if r > 0 else "move in opposite directions"
                y_label = f"Swing to {group} (pts)" if outcome == "Swing" else f"{group} primary vote 2026 (%)"

                cmap = {**GROUP_COLOURS, "Undetermined": "#BDBDBD"}
                present = [g for g in GROUP_ORDER + ["Undetermined"] if g in set(d["Winner2026"])]
                fig = px.scatter(d, x="Value", y=y_col, color="Winner2026", color_discrete_map=cmap,
                                 category_orders={"Winner2026": present}, hover_name="DistrictName",
                                 labels={"Value": measure, y_col: y_label, "Winner2026": "2026 winner"})
                # Dots: >= 8px with a white ring so overlapping dots stay distinct.
                fig.update_traces(marker=dict(size=10, opacity=0.9, line=dict(color="white", width=1.5)),
                                  hovertemplate="%{hovertext}<br>" + measure + ": %{x:.1f}<br>"
                                                + y_label + ": %{y:.1f}<extra></extra>")
                # Straight 'line of best fit' (least squares), neutral grey.
                slope, intercept = np.polyfit(d["Value"], d[y_col], 1)
                xs = np.array([d["Value"].min(), d["Value"].max()])
                fig.add_trace(go.Scatter(x=xs, y=slope * xs + intercept, mode="lines",
                                         line=dict(color="#7A7A7A", width=2, dash="dash"),
                                         name="Trend", hoverinfo="skip"))
                if outcome == "Swing":
                    fig.add_hline(y=0, line_color="#BDBDBD", line_width=1)
                fig.update_layout(title=dict(text=f"{measure} vs {y_label}  ·  r = {r:+.2f} ({strength})",
                                             font=dict(size=15)))
                fig = tidy(fig, 500)
                # Legend BELOW the plot: the long title needs the full width up top.
                fig.update_layout(legend=dict(orientation="h", yanchor="top", y=-0.18, x=0, xanchor="left"))
                st.plotly_chart(fig, config={"displayModeBar": False})
                st.caption(f"Each dot is a district ({len(d)} shown). r = {r:+.2f}: a {strength} relationship; "
                           f"the two {direction} across districts.")

        # --- Every measure's correlation with this party's outcome (statewide).
        with right:
            c = corr[(corr.PartyGroup == group) & (corr.Outcome == outcome)].copy()
            c = c.reindex(c["r"].abs().sort_values(ascending=True).index)    # strongest at the top
            fig = go.Figure(go.Bar(
                x=c["r"], y=c["Measure"], orientation="h",
                # Diverging: purple = positive, brown = negative (same as the swing map).
                marker=dict(color=np.where(c["r"] >= 0, "#5B3FB5", "#A0612B"), cornerradius=4),
                text=c["r"].map("{:+.2f}".format), textposition="outside", textfont=dict(color=TEXT),
                hovertemplate="%{y}: r = %{x:+.3f}<extra></extra>"))
            fig.update_xaxes(range=[-1, 1], zeroline=True, zerolinecolor="#BDBDBD")
            fig.update_layout(title=dict(text=f"All measures vs {group} ({outcome.lower()}), statewide",
                                         font=dict(size=15)))
            st.plotly_chart(tidy(fig, 480), config={"displayModeBar": False})
            st.caption("Worked out in SQL (v_census_swing_correlation). Statewide, so it ignores the region filter.")

        # --- Map of the chosen measure.
        melb_demo = st.toggle("Zoom to Melbourne", key="demo_melb",
                              help="Inner-city seats are tiny at state zoom.")
        demo_view = dict(center={"lat": -37.83, "lon": 145.0}, zoom=8.3) if melb_demo else \
            dict(center={"lat": -36.9, "lon": 144.6}, zoom=5.4)
        m = census[census["DistrictID"].isin(SCOPE)].merge(
            long[long.Measure == measure][["DistrictID", "Value"]], on="DistrictID")
        fig = px.choropleth_map(
            m, geojson=load_geojson(), featureidkey="properties.district", locations="DistrictName",
            color="Value", color_continuous_scale=SEQUENTIAL_SCALE, hover_name="DistrictName",
            hover_data={"DistrictName": False, "Value": ":.1f", "RegionName": True},
            labels={"Value": measure}, map_style=MAP_STYLE, opacity=0.85, **demo_view)
        fig.update_traces(marker_line_color="white", marker_line_width=0.8)
        fig.update_layout(title=dict(text=f"{measure}, 2021 Census", font=dict(size=15)),
                          height=520, margin=dict(l=0, r=0, t=50, b=0))
        st.plotly_chart(fig, config={"scrollZoom": True, "displayModeBar": False})

        st.warning(
            "**Areas, not people.** A pattern like \"seats with more renters swung to X\" does *not* mean "
            "renters voted X. Assuming it does is called the *ecological fallacy*. Also, the Census is "
            "from 2021, five years before this election.", icon="ℹ️")
        with st.expander("Census profile for every district"):
            st.dataframe(census[census["DistrictID"].isin(SCOPE)].drop(columns=["DistrictID"]), hide_index=True)


# =====================================================================
# TAB 6: HOW PEOPLE VOTED
# =====================================================================
with tab_voting:
    # Vote method is statewide (it isn't stored per district in the view).
    vm = load("vote_method")
    order = ["Election day", "Early", "Postal", "Other declaration"]
    fig = go.Figure()
    # In a sideways grouped bar chart the FIRST trace is drawn lowest, so add
    # 2026 first to get 2022 above 2026 (date order, top to bottom).
    for yr in (2026, 2022):
        t = vm[vm.ElectionYear == yr].set_index("VoteMethod").reindex(order)
        fig.add_trace(go.Bar(
            name=str(yr), y=order, x=t["SharePct"], orientation="h",
            marker=dict(color=YEAR_COLOURS[yr], cornerradius=4, line=dict(color="white", width=2)),
            text=t["SharePct"].map(lambda v: f"{v:.1f}%" if pd.notna(v) else ""),
            textposition="outside", textfont=dict(color=TEXT),
            hovertemplate=f"{yr} · %{{y}}: %{{x:.1f}}%<extra></extra>"))
    fig.update_layout(barmode="group", legend_traceorder="reversed",   # legend reads 2022, 2026
                      title=dict(text="How people voted, statewide (% of all votes)", font=dict(size=15)))
    fig.update_yaxes(categoryorder="array", categoryarray=order[::-1])
    fig.update_xaxes(ticksuffix="%")
    st.plotly_chart(tidy(fig, 360), config={"displayModeBar": False})

    # Turnout and informal: add raw counts THEN divide (averaging each seat's %
    # would give small seats the same weight as big ones).
    tu = scoped(load("turnout"))
    agg = tu.groupby("ElectionYear")[["Enrolment", "FormalVotes", "InformalVotes"]].sum()
    agg["Turnout"] = 100 * (agg.FormalVotes + agg.InformalVotes) / agg.Enrolment
    agg["Informal"] = 100 * agg.InformalVotes / (agg.FormalVotes + agg.InformalVotes)
    cols = st.columns(4)
    for i, (label, col) in enumerate((("Turnout", "Turnout"), ("Informal vote", "Informal"))):
        v22, v26 = agg.loc[2022, col], agg.loc[2026, col]
        diff = round(v26 - v22, 1) + 0.0      # "+ 0.0" turns -0.0 into 0.0
        cols[i * 2].metric(f"{label} 2026", f"{v26:.1f}%", delta=f"{diff:+.1f} pts vs 2022",
                           delta_color="off")
        cols[i * 2 + 1].metric(f"{label} 2022", f"{v22:.1f}%")
    if 2026 in not_final:
        st.caption("2026 turnout rises as the last postal and declaration votes are counted.")

    t26 = tu[tu.ElectionYear == 2026].sort_values("InformalPct", ascending=False).head(10)
    fig = go.Figure(go.Bar(
        x=t26["InformalPct"], y=t26["DistrictName"], orientation="h",
        marker=dict(color="#4D4D4D", cornerradius=4),
        text=t26["InformalPct"].map("{:.1f}%".format), textposition="outside",
        textfont=dict(color=TEXT),
        hovertemplate="%{y}: %{x:.2f}% informal<extra></extra>"))
    fig.update_yaxes(categoryorder="array", categoryarray=list(t26["DistrictName"])[::-1])
    fig.update_xaxes(ticksuffix="%")
    fig.update_layout(title=dict(text="Highest informal vote, 2026", font=dict(size=15)))
    st.plotly_chart(tidy(fig, 400), config={"displayModeBar": False})
    with st.expander("Turnout and informal vote for every seat"):
        st.dataframe(tu.sort_values(["ElectionYear", "DistrictName"]), hide_index=True)


# =====================================================================
# FOOTER
# =====================================================================
st.divider()
st.caption(
    f"Data mode: **{data_mode()}** ({'live from MySQL' if data_mode() == 'live' else 'snapshot CSVs'}). "
    "Results: Victorian Electoral Commission. Boundaries: Vicmap Admin, © State of Victoria, CC BY 4.0. "
    "Census: © Commonwealth of Australia (ABS), CC BY 4.0. "
    "Independent project, not affiliated with the VEC.")
