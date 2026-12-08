"""The far forecast tier: HRRR's hours 9 to 15, so the app can show twelve hours ahead (SeaWise D-447, D-448).

Pure Python (no numpy, no eccodes), so the pure tests reach it. The plan is SeaWise's
`docs/plans/2026-12-04-radar-12-hour.md`, section 3.

**What it draws.** The near tier (forecast.yml's forecast job) draws leads f00:15 to f09 every 15
minutes (`render.FORECAST_MINUTES`), and wind and cloud f00 to f06 hourly. The far tier draws:

  - radar leads f09:15 to f15 every 15 minutes, 24 leads, for the 21 close cells, the national
    frame and the 12 regional pictures. A picture for "now + x" comes from lead x + the run's age,
    and the app uses a run up to 3 hours old (its stale bound), so twelve hours ahead needs f15 at
    a 3-hour-old run: one lead more than a usual run's age needs, so the view never ends early on a
    late NOAA run (the plan's section 2);
  - wind and cloud hourly f07 to f15, 9 leads: the twelve-hour view's hours, and the last hours of
    today's six-hour view, which today say "No wind published for this hour" (Jason's Q4, D-448).

**Where.** Under `forecast-far/` on R2, a layer per directory: the close cells and national frame
(`manifest.json`, `"tier": "far"`), the regional pictures (`regional/`, `"tier": "regional"`, as the
near tier's own), `wind/` and `cloud/`. Rendered by `forecast-far.yml`, a workflow of its own with its
own concurrency group, so the far hours never hold the measured radar or the near forecast back (B-413);
forecast.yml's forecast job starts it (`far_gate.py`). The installed builds read none of it.
"""

# Radar leads, minutes: f09:15 to f15, every 15 minutes (24).
RADAR_MINUTES = list(range(9 * 60 + 15, 15 * 60 + 1, 15))

# Wind and cloud leads, minutes: f07 to f15, hourly (9). TCDC is in the hourly files only, and wind is
# published hourly for the reason wind.py gives.
FIELD_MINUTES = list(range(7 * 60, 15 * 60 + 1, 60))

# The manifests' own word for the tier. The regional pictures keep "regional", as the near tier's do.
TIER = "far"

# The bucket prefix every far layer lives under; neither main publish owns it (layers.TIERS).
PREFIX = "forecast-far/"

# Where phones (and the far gate) read the far tier: R2's public host.
HOST = "https://radar.seawiseweather.com"
MANIFEST_URL = HOST + "/" + PREFIX + "manifest.json"
NEAR_MANIFEST_URL = HOST + "/manifest.json"

# Cloudflare refuses Python's own User-Agent on this host with a 403 (its "error code: 1010",
# a banned browser signature; read 2026-12-04), so every request names itself.
USER_AGENT = "seawise-radar far tier (seawiseweather.com)"


def lead_range(minutes):
    """The manifest's `leadRange`: the first and last lead in minutes and their spacing.

    It says what the set is meant to hold; the frames say what it does hold (a lead NOMADS skipped is
    absent, never a neighbour's).
    """
    minutes = sorted(minutes)
    step = minutes[1] - minutes[0] if len(minutes) > 1 else 0
    return {"firstMinutes": minutes[0], "lastMinutes": minutes[-1], "stepMinutes": step}


def mark(manifest, leads, tier=TIER):
    """A far manifest's own words, beside the shape its near twin has: its `tier` and its `leadRange`.

    `tier=None` keeps the tier the manifest already names: the regional pictures stay "regional", as
    the near tier's do, and are told apart by where they live (`forecast-far/regional/`).
    """
    if tier is not None:
        manifest["tier"] = tier
    manifest["leadRange"] = lead_range(leads)
    return manifest


def run_of(iso):
    """'2026-12-04T13:00:00Z' -> '2026120413', or None when it is no run time."""
    if not isinstance(iso, str) or len(iso) < 13 or iso[4] != "-" or iso[7] != "-" or iso[10] != "T":
        return None
    key = iso[0:4] + iso[5:7] + iso[8:10] + iso[11:13]
    return key if is_run(key) else None


def is_run(key):
    """True for an HRRR run as YYYYMMDDHH."""
    return isinstance(key, str) and len(key) == 10 and key.isdigit() and 0 <= int(key[8:10]) <= 23
