"""
style.py
========
Colours and small chart helpers, so every chart in the app looks the same.

PARTY COLOURS: why these exact shades?
  Each party keeps its traditional colour family (Labor red, Coalition
  blue, Greens green, One Nation orange, independents teal), because
  readers expect that. But the standard shades clash for colour-blind
  readers, especially red vs green. These shades were picked by testing
  243 combinations through a colour-blindness checker:
    - worst colour-blind separation  9.8  (target 8 or more)
    - worst normal-vision separation 18.9 (minimum 15)
  The trick is lightness: Labor is a DARK red and the Greens a LIGHT
  green, so even someone who can't tell red from green sees dark vs light.
  Greens and teal are low-contrast on white, so they never carry meaning
  alone: every chart also has hover labels and a table.

  'Other' is plain grey on purpose (a catch-all, not a party).
"""

import plotly.graph_objects as go

# Fixed order: parties always appear in this order, in every chart.
GROUP_ORDER = ["Coalition", "Labor", "Greens", "One Nation", "Independent", "Other"]

GROUP_COLOURS = {
    "Labor":       "#A3172C",
    "Coalition":   "#2758C7",
    "Greens":      "#7CC243",
    "One Nation":  "#D9631A",
    "Independent": "#11A7BA",
    "Other":       "#9E9E9E",
}
UNDETERMINED_COLOUR = "#E3E3E3"   # seats with no winner yet: very light, clearly "empty"
RETAINED_COLOUR = "#E3E3E3"       # "changed hands" map: unchanged seats fade back

# Years: grey for the past, near-black for the present. Deliberately NOT a
# party colour, so a year is never mistaken for a party.
YEAR_COLOURS = {2022: "#A6A6A6", 2026: "#262626"}

# Swing maps: purple (gain) <-> grey (no change) <-> brown (loss).
# Diverging = two hues with a neutral grey middle. Not red/blue, which
# would wrongly suggest Labor/Coalition.
SWING_SCALE = [
    [0.0, "#7F3B08"],   # big loss (brown)
    [0.25, "#C9935A"],
    [0.5, "#EFEFEF"],   # no change (neutral grey)
    [0.75, "#9A8AD8"],
    [1.0, "#3F1F8F"],   # big gain (purple)
]

# Census maps: ONE hue, light -> dark (more of the measure = darker).
# Slate blue-grey: not a party colour, and not the swing map's purple/brown.
SEQUENTIAL_SCALE = [[0.0, "#F1F3F6"], [0.5, "#8C9AB3"], [1.0, "#2F3E5C"]]

TEXT = "#191919"
TEXT_MUTED = "#666666"
GRID = "#EBEBEB"


def order_groups(groups) -> list:
    """Sort party groups into the fixed GROUP_ORDER (unknown ones last)."""
    return sorted(set(groups), key=lambda g: GROUP_ORDER.index(g) if g in GROUP_ORDER else 99)


def tidy(fig: go.Figure, height: int = 360) -> go.Figure:
    """Shared look for every chart: quiet gridlines, no chart junk, legend on top."""
    fig.update_layout(
        height=height,
        margin=dict(l=10, r=10, t=40, b=10),
        font=dict(color=TEXT, size=13),
        plot_bgcolor="white",
        paper_bgcolor="white",
        # Legend top RIGHT: titles are top left, so the two never collide.
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=1, xanchor="right", title=None),
        hoverlabel=dict(bgcolor="white", font_color=TEXT),
    )
    fig.update_xaxes(gridcolor=GRID, zeroline=False, linecolor=GRID)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, linecolor=GRID)
    return fig


def dumbbell(df, label_col: str, v22: str, v26: str, value_fmt: str, title: str,
             colour_col: str | None = None, height: int | None = None) -> go.Figure:
    """A 'dumbbell' chart: one row per item, a grey dot for 2022, a coloured
    dot for 2026, joined by a line. Shows change at a glance (which way, how
    far) better than two separate bars.

    df must have one row per item, with the 2022 and 2026 values as columns.
    colour_col: column holding each row's colour for the 2026 dot.
    """
    fig = go.Figure()
    # The connecting lines (one thin grey line per row).
    for _, r in df.iterrows():
        fig.add_trace(go.Scatter(
            x=[r[v22], r[v26]], y=[r[label_col]] * 2, mode="lines",
            line=dict(color="#C8C8C8", width=2), hoverinfo="skip", showlegend=False))
    # 2022 dots (grey).
    fig.add_trace(go.Scatter(
        x=df[v22], y=df[label_col], mode="markers", name="2022", showlegend=False,
        marker=dict(size=12, color=YEAR_COLOURS[2022], line=dict(color="white", width=2)),
        hovertemplate=f"%{{y}} 2022: %{{x:{value_fmt}}}<extra></extra>"))
    # 2026 dots (party colour), with the value written next to each dot.
    colours = df[colour_col].tolist() if colour_col else YEAR_COLOURS[2026]
    fig.add_trace(go.Scatter(
        x=df[v26], y=df[label_col], mode="markers+text", name="2026", showlegend=False,
        marker=dict(size=14, color=colours, line=dict(color="white", width=2)),
        text=[format(v, value_fmt) for v in df[v26]],
        # Put each label on the OUTSIDE of its dot (away from the line):
        # right if the value went up, left if it went down.
        textposition=["middle right" if b >= a else "middle left" for a, b in zip(df[v22], df[v26])],
        textfont=dict(color=TEXT, size=12),
        hovertemplate=f"%{{y}} 2026: %{{x:{value_fmt}}}<extra></extra>"))
    # No legend: a "2026" legend swatch could only show ONE party's colour,
    # which would mislead. The subtitle explains the dots instead.
    fig.update_layout(title=dict(
        text=f"{title}<br><span style='font-size:12px;color:{TEXT_MUTED}'>"
             f"grey dot = 2022 · coloured dot = 2026</span>", font=dict(size=15)))
    fig.update_yaxes(categoryorder="array", categoryarray=list(df[label_col])[::-1])
    # Start the axis at 0: a cut-off axis exaggerates differences.
    fig.update_xaxes(rangemode="tozero")
    # Height follows the number of rows, so 2 rows don't get stretched tall.
    return tidy(fig, height or 110 + 48 * len(df))
