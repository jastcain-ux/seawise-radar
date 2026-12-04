#!/usr/bin/env python3
"""
Render NOAA MRMS *measured* reflectivity to PNG frames SeaWise can draw.

Why this exists
---------------
The forecast half of SeaWise's radar timeline has always been rendered here,
and it looks like weather. The measured half was NOAA's nowCOAST WMS — someone
else's pre-drawn tiles, painted nearest-neighbour with hard colour bands, which
at the zoom a boater actually uses reads as a grid of coloured squares.

That is not a resolution problem and buying a sharper source does not fix it.
It is a *rendering* problem, and this file already contains the fix: the same
cubic sampling, continuous ramp and soft edge that made the forecast frames
stop looking broken.

So the measured half is rendered here too, from the same kind of input.

What it does
------------
Takes NOAA MRMS MergedReflectivityQCComposite — the national radar mosaic, one
frame every two minutes, public domain on NOAA's open bucket — and writes one
PNG per timeline step plus a manifest, using `render.colourise` unchanged.

Why that matters beyond looks
-----------------------------
The two halves of the timeline now come out of one renderer with one palette
and one floor. They used to be matched by hand, and when they drifted apart
rain appeared to *thin out* exactly at "now" as the scrubber crossed over —
false calm at the instant of most interest. That class of bug is now
impossible rather than merely fixed.

Honesty rules carried over unchanged
------------------------------------
- A frame that could not be produced is ABSENT from the manifest, never
  substituted with a neighbouring time.
- Each frame carries the time it was *observed*, not when it was fetched.
- Below 15 dBZ is transparent, the same floor the forecast frames use
  (`render.RAMP`'s first stop).
"""
import json
import argparse, multiprocessing, datetime, gzip, io, json, math, os, re, sys, urllib.request

import numpy as np
import eccodes
from scipy import ndimage
from PIL import Image

from render import (ALPHA, CONUS_BBOX, MERCATOR_R, PALETTE, QUANTISER, RAMP,
                    RAMP_STEPS, colourise,
                    EDGE_FADE_DBZ, RESTORE_FLOOR_DBZ, SHAPE_HALO_PX)
from smoothing import shape
from peaks import band_tops, pixels_of, halo_bbox
from naming import style_revision
from coverage_mask import blind_cells, coverage_image, mask_name, pixel_coords, unseen
import canada
from steps import select

BUCKET = "https://noaa-mrms-pds.s3.amazonaws.com"
PRODUCT = "MergedReflectivityQCComposite_00.50"

# How far back the scrubber can reach, and how finely.
#
# Ten minutes matches what the app already thinned NOAA's four-minute mosaic
# to: closer spacing than that is more frames than anyone drags through, and
# the difference between two frames ten minutes apart is a movement you can
# see. Two hours is the window a boater actually uses — watching a line
# approach — rather than the seven hours nowCOAST offered and nobody scrubbed.
STEP_MINUTES = 10
HISTORY_MINUTES = 120

# Regional cells, not one national frame.
#
# This was a national 5120 px frame first, and it was the wrong shape of
# answer. A boater looks at about 35 miles of water; out of a frame spanning
# the whole country that view is *46 pixels wide*, and blown up to a phone
# screen it is mush. The renderer was right and the delivery was wrong.
#
# So each step is rendered once per cell instead. A cell is 5 x 4 degrees —
# roughly 480 x 440 km — drawn at 2400 x 1920, about 0.2 km/px. That is finer
# than MRMS's own 1 km grid, so nothing the mosaic knows is lost, and the cubic
# smoothing is baked in before the file reaches the phone: the app then
# magnifies a picture with no blocks in it rather than a grid.
#
# 2400 rather than 1200 was measured, not guessed. At 1200 a 35-mile view is
# 134 px and still soft; at 2400 it is 269 px and reads clean. The cost of the
# difference is 107 KB against 42 — and it is still *lighter* than the 400 KB
# national frame it replaces, which could not serve this zoom at all.
from cells import (CELL_ORIGINS, CELL_SIZE, CELL_SPAN,  # noqa: F401
                   MID_ORIGINS, MID_SIZE, MID_SPAN,
                   NATIONAL_BBOX, NATIONAL_ID, NATIONAL_SIZE,
                   REGIONAL_KEY, REGIONAL_PX_PER_DEGREE, REGIONAL_SIZE,
                   is_regional, regional_cells)


# Set before the pool forks, read inside the workers. Module-level because a
# forked child inherits them for free; passing the decoded grid as an argument
# would pickle tens of megabytes per cell.
_VALUES = _META = _SIZE = _OUT = _STAMP = None
_REV = None           # the drawing rule's revision, the last token of every measured name (item 21)
_TOPS = None          # (lats, lons) of the step's cores, found once on the mosaic (item 19)


def _render_one(cell):
    """Render one cell of the frame the pool was forked for."""
    name, bbox = cell
    try:
        # The national frame is the model's own resolution rather than a
        # cell's: at continental zoom the extra pixels carry nothing and cost
        # a boater bytes.
        # Each tier at its own size: close cells sharp, the middle tier at the
        # density the forecast half publishes, the national frame at the
        # model's own resolution.
        # The regional tier is 1:1 with the mosaic (item 11).
        px = pixel_size(name, _SIZE)
        # The national picture samples the 1 km mosaic every 2.6 cells; a
        # block maximum first, so no core between samples reads low (D-66's
        # "never weaker than measured", C-15, C-16; item 19).
        image = render(_VALUES, _META, bbox, px, tops=_TOPS,
                       block=NATIONAL_BLOCK_CELLS if name == NATIONAL_ID else None)
        image.save(os.path.join(_OUT, f"{name}-{_STAMP}-{_REV}.png"), optimize=True)
        return name, True, None
    except Exception as e:            # noqa: BLE001 - reported, never substituted
        return name, False, str(e)


def pixel_size(name, close_size):
    """A cell's picture size: the close tier at `close_size`, the others at their tier's."""
    if name == NATIONAL_ID:
        return NATIONAL_SIZE
    if is_regional(name):
        return REGIONAL_SIZE
    if name.startswith("wide-"):
        return MID_SIZE
    return close_size


def coverage_cells(wanted_cells):
    """The cells that get a coverage mask: the close and wide tiers, the only ones the card reads "dry" from."""
    return [(n, b) for n, b in wanted_cells if n != NATIONAL_ID and not is_regional(n)]


# A replaced mask stays named this long, for a phone still on the manifest that named it: the hour a phone keeps one,
# and ten minutes over, as the nowcast's prune (radar build 7, item 21).
REPLACED_KEEP = datetime.timedelta(minutes=70)


def _instant(text):
    """A manifest's time as an aware datetime, or None: a time with no zone is no time (the second re-check's note)."""
    try:
        when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def canada_block(held, previous):
    """The manifest's `canada` block (B-345): whether Canada's feed is in the mosaic, read at `canada.WITNESSES`.

    `held` is (when, values, meta) for the newest step the run read; `observedTime` is that step's. A run that
    read no step, or only one older than the block's own (a step re-read to mend a frame), keeps the last
    manifest's block, its own time standing, for the app to age, as `write_coverage` does; with none, None.
    """
    previous = previous if isinstance(previous, dict) else None
    before = _instant(previous.get("observedTime")) if previous else None
    if held is None or (before is not None and held[0] <= before):
        return previous
    when, values, meta = held
    feed, radars = canada.in_mosaic(values, meta)
    return {"observedTime": when.isoformat().replace("+00:00", "Z"), "inMosaic": feed, "radars": radars}


def write_coverage(out, wanted, close_size, held, previous, now=None):
    """The manifest's `coverage` block (B-33 item 2), each mask it names drawn if it is not on disk.

    `held` is (when, values, meta) for the newest step the run read. The masks
    are named by what they show (`coverage_mask.mask_name`), so while NOAA's
    coverage stands still every run names the files already there and draws
    nothing. `previous`, the last manifest's block, stands while its masks are
    on disk when the run read no step, or only one older than the block's own
    (a step re-read to mend a frame): coverage is never turned back to an older
    reading (the re-check reader's SF2). A mask that fails is left out, never
    substituted. A mask the last block named and this one does not is kept
    under `replaced` for `REPLACED_KEEP` from `now`, the clock when this
    manifest is written (not the step's time, which can be minutes older:
    the second re-check's note), so a phone on the last manifest still finds
    it, and a coverage that moves back finds it on disk.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    previous = previous if isinstance(previous, dict) else {}
    last = [f for f in previous.get("frames", []) if isinstance(f, dict) and f.get("image")]
    last_standing = bool(last) and all(os.path.exists(os.path.join(out, f["image"])) for f in last)
    last_time = _instant(previous.get("observedTime"))
    if held is None or (last_standing and last_time is not None and held[0] < last_time):
        return previous if last_standing else None
    when, values, meta = held
    blind = blind_cells(values)
    frames = []
    for name, bbox in wanted:
        px = pixel_size(name, close_size)
        image = mask_name(name, blind, meta, bbox, px, SHAPE_HALO_PX)
        path = os.path.join(out, image)
        if not os.path.exists(path):
            try:
                # Written aside and moved into place, so a failure never leaves a broken mask under its name.
                coverage_image(unseen(values, meta, bbox, px, MERCATOR_R, SHAPE_HALO_PX)).save(
                    path + ".part", format="PNG", optimize=True)
                os.replace(path + ".part", path)
            except Exception as e:                          # noqa: BLE001 - reported, never substituted
                print(f"  coverage {when:%H:%M}Z {name}: SKIPPED: {e}", file=sys.stderr)
                continue
        frames.append({"cell": name, "image": image})
    if not frames:
        return previous if last_standing else None
    named = {f["image"] for f in frames}
    replaced, seen = [], set()
    carried = previous.get("replaced") if isinstance(previous.get("replaced"), list) else []
    for entry in carried + [dict(f, replacedAt=None) for f in last]:
        if not isinstance(entry, dict) or not entry.get("image"):
            continue
        image = entry["image"]
        if image in named or image in seen or not os.path.exists(os.path.join(out, image)):
            continue
        at = _instant(entry.get("replacedAt")) if entry.get("replacedAt") else now
        if at is None or now - at >= REPLACED_KEEP:
            continue
        seen.add(image)
        replaced.append({"cell": entry.get("cell"), "image": image,
                         "replacedAt": at.isoformat().replace("+00:00", "Z")})
    block = {"observedTime": when.isoformat().replace("+00:00", "Z"),
             "meaning": "alpha 255 where no radar sees: never rain, and never dry",
             "frames": frames}
    if replaced:
        block["replaced"] = replaced
    return block


def cells():
    """Every cell as (id, bbox) with bbox west/south/east/north.

    The national frame comes last, and is the same whole-domain picture the
    forecast half publishes. NOAA's own national tiles served this zoom for one
    release and could not animate: every step is a different time, so each one
    refetched twenty-odd tiles over the network and the map flashed once per
    step. One image does not.
    """
    out = [(name, (west, south, west + CELL_SPAN[0], south + CELL_SPAN[1]))
           for name, west, south in CELL_ORIGINS]
    # The middle tier, prefixed so its ids cannot collide with a close cell's.
    # A view too wide for a close cell lands here instead of falling all the way
    # to the national frame, which is blocky over a few hundred miles.
    out += [(f"wide-{name}", (west, south, west + MID_SPAN[0], south + MID_SPAN[1]))
            for name, west, south in MID_ORIGINS]
    out.append((NATIONAL_ID, NATIONAL_BBOX))
    return out

# Written as a 256-colour PNG rather than RGBA.
#
# Measured against a real frame it is 543 KB instead of 1,593 KB — a third of
# the bytes — and the two are indistinguishable side by side, because the
# picture only ever contains ramp colours at a fixed set of alphas. The
# boater's data allowance is part of the product; a picture that costs three
# times as much to look at is not a better picture.
PALETTE_COLOURS = 256   # no longer used to write frames; kept for the nowcast import
# 0.7 of a cell, with the peaks put back afterwards (`smoothing.shape`). With a
# plain smooth a 1 km core lost 4 to 8 dBZ; with the peaks restored the strongest
# core loses nothing and the smallest about 0.9 dBZ on real frames — the table is
# in `smoothing.py` (D-66, superseding D-65's "measured gets none").
SMOOTH_CELLS = 0.7

# Values below this are "no echo" or "no coverage" rather than weak returns.
# MRMS uses -99 for the first and -999 for the second; both must be pulled up
# before interpolation or cubic ringing throws huge negative overshoot into the
# edge of every cell.
NO_ECHO = -30.0


def _get(url, timeout=90):
    return urllib.request.urlopen(urllib.request.Request(url), timeout=timeout).read()


def list_frames(day):
    """Every published frame for a UTC day, oldest first."""
    url = f"{BUCKET}/?list-type=2&prefix=CONUS/{PRODUCT}/{day}/&max-keys=1000"
    body = _get(url, timeout=60).decode()
    return re.findall(r"<Key>([^<]+)</Key>", body)


def observed_time(key):
    """The moment the mosaic describes, read off the filename."""
    m = re.search(r"_(\d{8})-(\d{6})\.grib2", key)
    if not m:
        return None
    return datetime.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(
        tzinfo=datetime.timezone.utc)


def wanted_keys(now=None):
    """One key per timeline step, newest last.

    Frames arrive about every two minutes; each ten-minute clock boundary takes
    the frame nearest it, and the newest frame closes the list. A step with
    nothing within half a step is left out rather than filled from further
    away — a gap the app can state is better than a frame under the wrong
    label.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    keys = []
    for day in {(now - datetime.timedelta(minutes=HISTORY_MINUTES)).strftime("%Y%m%d"),
                now.strftime("%Y%m%d")}:
        try:
            keys += list_frames(day)
        except Exception as e:
            print(f"  listing {day} failed: {e}", file=sys.stderr)
    stamped = sorted((observed_time(k), k) for k in keys if observed_time(k))
    # On the clock, not on the newest frame — see steps.py for why the stamps
    # drifted and every run redrew all 832 frames (HelmCast B-20, 2026-09-03).
    return select(stamped, STEP_MINUTES, HISTORY_MINUTES)


def read_frame(key):
    """dBZ on the mosaic's own lat/lon grid, plus what it takes to place it."""
    raw = _get(f"{BUCKET}/{key}", timeout=120)
    data = gzip.decompress(raw) if key.endswith(".gz") else raw
    path = os.path.join(os.environ.get("TMPDIR", "/tmp"), "mrms-frame.grib2")
    with open(path, "wb") as f:
        f.write(data)
    try:
        with open(path, "rb") as f:
            gid = eccodes.codes_grib_new_from_file(f)
            if gid is None:
                raise ValueError("not a GRIB message")
            meta = {k: eccodes.codes_get(gid, k) for k in (
                "Ni", "Nj",
                "latitudeOfFirstGridPointInDegrees", "longitudeOfFirstGridPointInDegrees",
                "iDirectionIncrementInDegrees", "jDirectionIncrementInDegrees",
                "jScansPositively")}
            values = eccodes.codes_get_values(gid).reshape(meta["Nj"], meta["Ni"])
            eccodes.codes_release(gid)
        return values, meta, len(raw)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


NATIONAL_BLOCK_CELLS = 3


def grid_tops(values, meta):
    """(lats, lons) of every core's top on the mosaic's own grid (`peaks.band_tops`)."""
    field = np.where(values < NO_ECHO, NO_ECHO, values)
    edges = [stop for stop, _ in RAMP if stop >= RESTORE_FLOOR_DBZ]
    rows, cols = band_tops(field, edges)
    if rows.size == 0:
        return np.array([]), np.array([])
    lon0 = meta["longitudeOfFirstGridPointInDegrees"]
    if lon0 > 180:
        lon0 -= 360
    lat0 = meta["latitudeOfFirstGridPointInDegrees"]
    di, dj = meta["iDirectionIncrementInDegrees"], meta["jDirectionIncrementInDegrees"]
    lats = lat0 + rows * dj if meta.get("jScansPositively") else lat0 - rows * dj
    return lats, lon0 + cols * di


def render(values, meta, bbox, size, tops=None, block=None):
    """Cubic-spline sample from the mosaic's lat/lon grid into web mercator.

    `tops` (lats, lons): the step's cores from `grid_tops`, restored in this
    picture at their own places; the picture is shaped with a halo and
    cropped back (item 19). `block`: a block maximum of that many cells over
    the mosaic before sampling, for the national picture.

    The same sampling the forecast frames use, and for the same reason: a
    storm edge is not a square, and nearest-neighbour draws one anyway. See
    `render.render` for the measurements that settled cubic over bilinear and
    over a blur — blurring shaves the top off every core, which understates
    exactly what a boater needs to see.
    """
    # No-coverage and no-echo are not weak returns. Left at -999 they ring
    # violently through a cubic filter and paint a dark halo round every cell.
    field = np.where(values < NO_ECHO, NO_ECHO, values)
    if block:
        field = ndimage.maximum_filter(field, size=block, mode="nearest")

    di = meta["iDirectionIncrementInDegrees"]

    wanted, wanted_size = bbox, size
    bbox, size = halo_bbox(bbox, size, SHAPE_HALO_PX)
    # The pixel grid is coverage_mask.py's, shared with the masks (B-33 item 2).
    fx, fy, inside = pixel_coords(meta, bbox, size, MERCATOR_R)
    interpolated = ndimage.map_coordinates(field, [fy, fx], order=3,
                                           mode="nearest", prefilter=True)
    sampled = np.where(inside, interpolated, -99.0)
    places = pixels_of(tops[0], tops[1], bbox, size) if tops is not None else None
    sampled, before, after = shape(sampled, di, bbox, size, SMOOTH_CELLS, tops=places,
                                   painted=(RAMP[0][0], RAMP[0][0] + EDGE_FADE_DBZ))
    if before - after > 0.3:
        print(f"smooth: peak {before:.1f} -> {after:.1f} dBZ on {size[0]}x{size[1]}", flush=True)
    h = SHAPE_HALO_PX
    sampled = sampled[h:-h, h:-h]
    bbox, size = wanted, wanted_size
    return Image.fromarray(colourise(sampled))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="out/observed", help="directory to write frames into")
    ap.add_argument("--width", type=int, default=CELL_SIZE[0], help="cell width in pixels")
    ap.add_argument("--limit", type=int, default=0, help="render at most this many steps")
    ap.add_argument("--only", default="", help="render just this cell, for checking one place")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    size = (args.width, args.width * CELL_SIZE[1] // CELL_SIZE[0])

    steps = wanted_keys()
    if args.limit:
        steps = steps[-args.limit:]
    if not steps:
        raise SystemExit("no MRMS frames listed; leaving the previous manifest in place")

    # The regional tier renders beside the three tiers; its frames go under
    # the manifest's `regional` key, which the installed builds ignore.
    wanted_cells = [c for c in cells() + regional_cells() if not args.only or c[0] == args.only]

    # Redraw everything when the drawing rule changed, the way the forecast's
    # workflow gate does. Without this the loop kept twelve old-style frames
    # against one new one for three hours after a style change, because the
    # renderer only draws stamps it has not seen (D-65, 2026-09-02).
    style = {"alpha": ALPHA, "smoothing": SMOOTH_CELLS, "rampSteps": RAMP_STEPS,
             "palette": PALETTE, "quantiser": QUANTISER}
    try:
        with open(os.path.join(args.out, "manifest.json")) as f:
            published = json.load(f)
    except (OSError, ValueError):
        published = {}
    # The rule's revision is in every name, so a restyle renders new names
    # beside the old ones (item 21, B-272) instead of unlinking and redrawing
    # the same names with new bytes; prune.py removes the old names once
    # their stamps age out.
    rev = style_revision(style)
    if any(published.get(k) != v for k, v in style.items()):
        print(f"drawing rule changed; drawing every measured frame under revision {rev}")

    frames, regional_frames, downloaded, reused, rendered = [], [], 0, 0, 0
    held = None         # (when, values, meta) of the newest step read, which the coverage masks are drawn from

    def file_frame(name, when, image_name):
        entry = {"observedTime": when.isoformat().replace("+00:00", "Z"), "cell": name, "image": image_name}
        (regional_frames if is_regional(name) else frames).append(entry)
    for when, key in steps:
        stamp = when.strftime("%Y%m%dT%H%M") + "Z"
        # Which cells still need this step. One GRIB read serves all of them,
        # so the download only happens if at least one is missing.
        todo = [(name, bbox) for name, bbox in wanted_cells
                if not os.path.exists(os.path.join(args.out, f"{name}-{stamp}-{rev}.png"))]
        values = meta = None
        if todo:
            try:
                values, meta, nbytes = read_frame(key)
                downloaded += nbytes
                held = (when, values, meta)
            except Exception as e:
                # Absent, never substituted.
                print(f"  {when:%H:%M}Z  SKIPPED: {e}", file=sys.stderr)
                continue

        # Cells are rendered in parallel across the runner's cores.
        #
        # Measured 2026-09-02 on a real run: this step took **689 seconds**,
        # eleven and a half minutes, and it is the reason the app kept showing
        # "NOAA's live radar isn't responding". The frames were correct; they
        # were simply older than the 30-minute staleness limit by the time the
        # run finished, so the app refused to draw them — which is the right
        # behaviour and must not be loosened.
        #
        # The work is 43 independent reprojections of one grid onto one cell
        # each, run one after another on a four-core machine. Nothing about it
        # was serial except the loop.
        #
        # `fork` is the default on Linux, so each worker inherits the decoded
        # grid rather than having it pickled across — the array is tens of
        # megabytes and sending it per cell would cost more than the drawing.
        for name, bbox in wanted_cells:
            image_name = f"{name}-{stamp}-{rev}.png"
            if os.path.exists(os.path.join(args.out, image_name)):
                file_frame(name, when, image_name)
                reused += 1

        missing = [(n, b) for n, b in wanted_cells
                   if not os.path.exists(os.path.join(args.out, f"{n}-{stamp}-{rev}.png"))]
        if missing:
            global _VALUES, _META, _SIZE, _OUT, _STAMP, _TOPS, _REV
            _VALUES, _META, _SIZE, _OUT, _STAMP, _REV = values, meta, size, args.out, stamp, rev
            _TOPS = grid_tops(values, meta)     # the step's cores, once, before the pool forks
            # Forked by name, as the runner's Python 3.12 does by default: the workers read the grid set above,
            # which a spawned or forkserver worker would not hold (the re-check reader's note).
            with multiprocessing.get_context("fork").Pool(processes=min(len(missing), os.cpu_count() or 2)) as pool:
                for name, ok, err in pool.imap_unordered(_render_one, missing):
                    if ok:
                        file_frame(name, when, f"{name}-{stamp}-{rev}.png")
                        rendered += 1
                    else:
                        print(f"  {when:%H:%M}Z {name}: SKIPPED: {err}", file=sys.stderr)

        if todo:
            kb = sum(os.path.getsize(os.path.join(args.out, f"{n}-{stamp}-{rev}.png"))
                     for n, _ in wanted_cells
                     if os.path.exists(os.path.join(args.out, f"{n}-{stamp}-{rev}.png"))) / 1024
            print(f"  {when:%H:%M}Z  {len(todo)} cells  ->  {kb:6.0f} KB total")

    if not frames:
        raise SystemExit("no frames rendered; leaving the previous manifest in place")

    # Where no radar sees (B-33 item 2), from the newest step read: after the
    # frames and before the manifest, so a manifest names only masks on disk.
    # A layer, not the screen: any failure here costs the masks, never the
    # frames or the manifest.
    try:
        coverage = write_coverage(args.out, coverage_cells(wanted_cells), size, held, published.get("coverage"))
    except Exception as e:                                  # noqa: BLE001 - reported, never substituted
        print(f"::error::coverage masks skipped this run: {e}")
        coverage = None
    # Whether Canada's feed is in the mosaic (B-345), from the same step. A layer of facts, not the screen: a
    # failure costs the block, and with no block the app does not count Canada's radars.
    try:
        canada_seen = canada_block(held, published.get("canada"))
    except Exception as e:                                  # noqa: BLE001 - reported, never substituted
        print(f"::error::Canada's feed check skipped this run: {e}")
        canada_seen = None

    manifest = {
        "product": "MRMS MergedReflectivityQCComposite",
        "field": "composite reflectivity",
        "source": "NOAA MRMS, public domain",
        "generatedAt": datetime.datetime.now(datetime.timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z"),
        "stepMinutes": STEP_MINUTES,
        "dbzFloor": RAMP[0][0],
        "smoothing": SMOOTH_CELLS,
        "alpha": ALPHA,
        "rampSteps": RAMP_STEPS,
        "palette": PALETTE,
        "quantiser": QUANTISER,
        "size": {"width": size[0], "height": size[1]},
        "cells": [{"id": name,
                   "bbox": {"west": b[0], "south": b[1], "east": b[2], "north": b[3]}}
                  for name, b in wanted_cells if not is_regional(name)],
        # The regional tier (radar build 7, item 11): a key the installed builds
        # ignore, so 1.0 (12) and the testers' builds never draw these pictures.
        REGIONAL_KEY: {
            "pxPerDegree": REGIONAL_PX_PER_DEGREE,
            "size": {"width": REGIONAL_SIZE[0], "height": REGIONAL_SIZE[1]},
            "cells": [{"id": name, "bbox": {"west": b[0], "south": b[1], "east": b[2], "north": b[3]}}
                      for name, b in wanted_cells if is_regional(name)],
            "frames": regional_frames,
        },
        "frames": frames,
    }
    # Where no radar sees (B-33 item 2), under a key the installed builds ignore: one mask per close and wide cell,
    # each its picture's size and pixels, alpha 255 where no radar sees; `observedTime` is the step it was read
    # from. Its absence means nothing is known, never that everything is seen.
    if coverage:
        manifest["coverage"] = coverage
    # Whether Canada's radars are in NOAA's mosaic (B-345), under a key the installed builds ignore: `inMosaic` true
    # when at most one of `canada.WITNESSES`' radars is absent at `observedTime`, and each witness by its
    # ECCC id. Its absence means nothing is known, never that Canada is in.
    if canada_seen:
        manifest["canada"] = canada_seen
    with open(os.path.join(args.out, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1)
    print(f"{len(steps)} steps x {len(wanted_cells)} cells: "
          f"{rendered} rendered, {reused} reused, {downloaded/1e6:.1f} MB pulled from MRMS")


if __name__ == "__main__":
    main()
