"""Is Canada's feed in NOAA's mosaic? (SeaWise B-345.) Pure: numpy only, so `test_canada.py` runs without eccodes.

The app counts Canada's radars as seeing the water within 145 km of them (B-341, D-353), from a table: nothing
told it whether their feed is in MRMS at this moment. MRMS lost it from 2023-06-05 to 2023-11-28, and in such an
outage water like Isle Royale stays inside a NOAA radar's 460 km reach, so MRMS still marks it covered (-99) from
that radar's high beam, the coverage masks (B-33) do not catch it, and the radar screen would draw it clear with
no line where a Canadian radar is the only one that sees it low.

So each measured run reads witness points from the newest step it read, the same grid the frames are drawn
from: points (land and lake alike) near eight of the Canadian radars the app counts, more than 500 km from every NOAA radar in the
app's own table (`RadarReach.sites`) and inside MRMS's grid, so that only a Canadian radar can mark it covered.
A radar is present when at least half its points read covered (-99 or an echo, not -999); the feed is in when
at most one witness is absent (MAY_BE_ABSENT). One radar down for maintenance does not take the others out; a
lost feed reads absent at every witness; two absent read out. Not "more than half": only two witnesses (CASLA,
CASRF) lie inside the box where the app counts Canada's radars (the other six are in its table but outside that
box, so they change nothing on screen today and serve here as witnesses only), so the five western ones alone would have read the
feed in while the radars near the Great Lakes were lost (the promise-check reader's S2). Read on NOAA's own files (the batch 13 lane, `b345/sample-2026-11-02.txt`):
2023-06-01 and 2023-06-04, before that outage, 8 of 8 present; 2023-08-01, inside it, 0 of 8, every point -999;
2023-12-15 and 2026-11-02 23:40Z, 8 of 8.

Written to the measured manifest as `canada` (`observed.canada_block`), a key the installed builds ignore. Its
absence means nothing is known: the app counts Canada's radars only on a fresh `inMosaic: true`.

The points come from the app's tables at `main` 3485a6f (the lane's `b345/witnesses.py`): 30, 50, 70 and 90 km
from the site on twelve bearings, kept where more than 500 km from every NOAA radar (NOAA's reach in MRMS ends at
460 km, D-309) and inside 20.1 to 54.9N, 129.9 to 60.1W. A radar ECCC moves or retires, or a NOAA radar added near
one, changes nothing until they are generated again.
"""
import numpy as np

from coverage_mask import NO_COVERAGE_BELOW

# A radar is present when at least this share of its points read covered.
PRESENT_SHARE = 0.5
# The feed is in while no more witnesses than this are absent.
MAY_BE_ABSENT = 1

WITNESSES = {
    # 42 points, 638 km or more from every NOAA radar, 90 km or less from the site
    "CASCL": (
        (54.649, -110.061), (54.612, -109.828), (54.513, -109.659), (54.378, -109.598), (54.243, -109.662),
        (54.145, -109.831), (54.109, -110.061), (54.145, -110.292), (54.243, -110.461), (54.378, -110.525),
        (54.513, -110.464), (54.612, -110.294), (54.829, -110.061), (54.768, -109.672), (54.602, -109.389),
        (54.376, -109.289), (54.152, -109.396), (53.989, -109.679), (53.929, -110.061), (53.989, -110.444),
        (54.152, -110.726), (54.376, -110.833), (54.602, -110.734), (54.768, -110.451), (54.69, -109.118),
        (54.374, -108.981), (54.061, -109.132), (53.833, -109.528), (53.749, -110.061), (53.833, -110.595),
        (54.061, -110.99), (54.374, -111.142), (54.69, -111.005), (54.778, -108.846), (54.371, -108.672),
        (53.968, -108.87), (53.676, -109.378), (53.569, -110.061), (53.676, -110.745), (53.968, -111.253),
        (54.371, -111.451), (54.778, -111.277),
    ),
    # 48 points, 609 km or more from every NOAA radar, 90 km or less from the site
    "CASCV": (
        (53.83, -114.144), (53.794, -113.916), (53.695, -113.75), (53.56, -113.69), (53.425, -113.752),
        (53.327, -113.919), (53.291, -114.144), (53.327, -114.37), (53.425, -114.537), (53.56, -114.599),
        (53.695, -114.539), (53.794, -114.373), (54.01, -114.144), (53.949, -113.762), (53.784, -113.485),
        (53.558, -113.387), (53.334, -113.492), (53.171, -113.769), (53.111, -114.144), (53.171, -114.52),
        (53.334, -114.797), (53.558, -114.901), (53.784, -114.804), (53.949, -114.527), (54.19, -114.144),
        (54.105, -113.608), (53.872, -113.22), (53.556, -113.085), (53.242, -113.233), (53.014, -113.621),
        (52.931, -114.144), (53.014, -114.668), (53.242, -115.056), (53.556, -115.204), (53.872, -115.069),
        (54.105, -114.681), (54.37, -114.144), (54.26, -113.452), (53.959, -112.953), (53.553, -112.782),
        (53.15, -112.976), (52.858, -113.474), (52.751, -114.144), (52.858, -114.815), (53.15, -115.313),
        (53.553, -115.507), (53.959, -115.336), (54.26, -114.837),
    ),
    # 43 points, 502 km or more from every NOAA radar, 90 km or less from the site
    "CASLA": (
        (48.821, -77.808), (48.785, -77.603), (48.686, -77.454), (48.551, -77.401), (48.416, -77.456),
        (48.318, -77.605), (48.282, -77.808), (48.318, -78.011), (48.416, -78.16), (48.551, -78.216),
        (48.686, -78.162), (48.785, -78.013), (49.001, -77.808), (48.94, -77.466), (48.775, -77.217),
        (48.549, -77.129), (48.325, -77.222), (48.161, -77.471), (48.102, -77.808), (48.161, -78.145),
        (48.325, -78.394), (48.549, -78.487), (48.775, -78.399), (48.94, -78.15), (49.181, -77.808),
        (49.096, -77.327), (48.863, -76.979), (48.547, -76.857), (48.234, -76.99), (48.005, -78.279),
        (48.234, -78.627), (48.547, -78.759), (48.863, -78.637), (49.096, -78.289), (49.361, -77.808),
        (49.251, -77.188), (48.951, -76.741), (48.545, -76.585), (47.849, -78.411), (48.142, -78.859),
        (48.545, -79.031), (48.951, -78.875), (49.251, -78.428),
    ),
    # 27 points, 508 km or more from every NOAA radar, 90 km or less from the site
    "CASMB": (
        (46.22, -60.205), (45.68, -60.205), (45.716, -60.398), (45.814, -60.54), (45.949, -60.593),
        (46.084, -60.542), (46.183, -60.4), (46.399, -60.205), (45.5, -60.205), (45.56, -60.526), (45.724, -60.763),
        (45.948, -60.852), (46.173, -60.768), (46.339, -60.531), (46.579, -60.205), (45.32, -60.205),
        (45.404, -60.654), (45.632, -60.985), (45.946, -61.111), (46.262, -60.994), (46.494, -60.662),
        (46.759, -60.205), (45.14, -60.205), (45.247, -60.78), (45.541, -61.206), (46.35, -61.221),
        (46.649, -60.795),
    ),
    # 48 points, 514 km or more from every NOAA radar, 90 km or less from the site
    "CASPG": (
        (53.885, -122.955), (53.849, -122.726), (53.75, -122.56), (53.615, -122.5), (53.48, -122.562),
        (53.382, -122.729), (53.346, -122.955), (53.382, -123.181), (53.48, -123.347), (53.615, -123.409),
        (53.75, -123.35), (53.849, -123.183), (54.065, -122.955), (54.004, -122.572), (53.838, -122.295),
        (53.613, -122.197), (53.389, -122.302), (53.225, -122.579), (53.166, -122.955), (53.225, -123.33),
        (53.389, -123.608), (53.613, -123.713), (53.838, -123.615), (54.004, -123.337), (54.245, -122.955),
        (54.159, -122.417), (53.927, -122.029), (53.611, -121.894), (53.297, -122.042), (53.069, -122.431),
        (52.986, -122.955), (53.069, -123.479), (53.297, -123.867), (53.611, -124.016), (53.927, -123.881),
        (54.159, -123.492), (54.425, -122.955), (54.314, -122.261), (54.014, -121.762), (53.608, -121.59),
        (53.205, -121.784), (52.913, -122.284), (52.806, -122.955), (52.913, -123.626), (53.205, -124.125),
        (53.608, -124.319), (54.014, -124.148), (54.314, -123.648),
    ),
    # 20 points, 502 km or more from every NOAA radar, 90 km or less from the site
    "CASRA": (
        (52.79, -107.443), (52.754, -107.22), (52.655, -107.828), (52.754, -107.666), (52.97, -107.443),
        (52.909, -107.07), (52.744, -106.799), (52.744, -108.086), (52.909, -107.815), (53.15, -107.443),
        (53.065, -106.919), (52.832, -106.54), (52.832, -108.345), (53.065, -107.966), (53.33, -107.443),
        (53.22, -106.767), (52.92, -106.28), (52.513, -108.773), (52.92, -108.605), (53.22, -108.119),
    ),
    # 30 points, 502 km or more from every NOAA radar, 90 km or less from the site
    "CASRF": (
        (49.551, -81.794), (49.515, -81.586), (49.416, -81.435), (49.281, -81.38), (49.146, -81.437),
        (49.047, -81.588), (49.011, -81.794), (49.281, -82.207), (49.416, -82.153), (49.515, -82.002),
        (49.731, -81.794), (49.67, -81.446), (49.505, -81.194), (49.279, -81.105), (49.055, -81.2),
        (48.891, -81.452), (49.505, -82.394), (49.67, -82.141), (49.911, -81.794), (49.825, -81.306),
        (49.593, -80.953), (49.277, -80.829), (48.964, -80.963), (49.825, -82.282), (50.091, -81.794),
        (49.981, -81.165), (49.681, -80.711), (49.275, -80.553), (48.872, -80.728), (49.981, -82.423),
    ),
    # 5 points, 504 km or more from every NOAA radar, 90 km or less from the site
    "CASSM": (
        (51.836, -113.399), (51.75, -113.908), (52.016, -113.399), (51.905, -112.743), (51.905, -114.055),
    ),
}


def readings(values, meta, points):
    """MRMS's value at each (lat, lon), the nearest cell; NaN for a point outside the grid."""
    lon0 = meta["longitudeOfFirstGridPointInDegrees"]
    if lon0 > 180:
        lon0 -= 360
    lat0 = meta["latitudeOfFirstGridPointInDegrees"]
    di = meta["iDirectionIncrementInDegrees"]
    dj = meta["jDirectionIncrementInDegrees"]
    out = []
    for lat, lon in points:
        row = round((lat - lat0) / dj) if meta.get("jScansPositively") else round((lat0 - lat) / dj)
        col = round((lon - lon0) / di)
        inside = 0 <= row < meta["Nj"] and 0 <= col < meta["Ni"]
        out.append(float(values[row, col]) if inside else float("nan"))
    return out


def in_mosaic(values, meta, witnesses=None):
    """(feed in, {radar: present}). A point outside the grid, or NaN, counts as not covered."""
    witnesses = WITNESSES if witnesses is None else witnesses
    radars = {}
    for radar, points in witnesses.items():
        got = np.array(readings(values, meta, points), dtype=float)
        covered = int(np.sum(np.isfinite(got) & (got >= NO_COVERAGE_BELOW)))
        radars[radar] = covered >= PRESENT_SHARE * len(points)
    return sum(not present for present in radars.values()) <= MAY_BE_ABSENT, radars
