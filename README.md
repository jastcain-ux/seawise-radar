# Forecast radar frames

Renders NOAA HRRR composite reflectivity into PNG frames the app draws over
the map for the next six hours, and with the far tier (the last section) for
twelve.

## Why the app needs this at all

Radar measures what is already in the air. NOAA publishes observed
reflectivity as map tiles, but **no forecast reflectivity** — that exists only
as HRRR model output in GRIB2 on NOMADS. Every weather app showing "future
radar" is either extrapolating recent frames (useful for about an hour, then
it falls apart) or rendering this same model, usually bought from a vendor
whose pricing is quote-only.

The data is free and public domain. The missing piece was something to turn
the files into images. That is all this is.

## What it costs

About 16 MB pulled from NOMADS per run, because the GRIB index sidecar lets
us range-request only the reflectivity record — 0.3 MB instead of the 130 MB
full file. Frames every 15 minutes out to 9 hours, although the app scrubs six. Quarter
hours are HRRR's own sub-hourly cadence, so each step is a real model frame
rather than an interpolated one. The extra hours cover run lag: the newest
complete run is always one to two hours behind the clock, so a six-hour series
ran out before the end of a six-hour scrubber.

Note that sub-hourly GRIB files hold four lead times each, so the index has to
be matched on the lead label as well as the field name — taking the first REFC
record returns :15 for every quarter hour asked for.

Output is 36 national PNGs at 4096x2304 — about 1.4 km per pixel, finer than
the model's own 3 km grid because the app upscales a national frame down to a
single bay. Overwritten hourly. Rendering takes a few seconds.

## Running it by hand

```bash
pip install -r requirements.txt
python render.py --out out
```

Writes `refc-f01.png` … `refc-f06.png` and `manifest.json` into `out/`.

## The workflows

These live in a **separate public repository**, because the app repo is
private and private repos do not get unlimited Actions minutes. Nothing
sensitive is published by doing this — it is a script reading public NOAA data.
Every picture goes to the Cloudflare R2 bucket `seawise-radar`, served at
`https://radar.seawiseweather.com` (`publish_r2.py`, below); its three secrets
are the repository's.

- **`radar.yml`, the measured radar**, started every 15 minutes by the outside
  timer (SeaWise D-169, a Cloudflare Worker that dispatches it) and by GitHub's
  own schedule when that fires: the measured frames, lightning, the nowcast and
  their R2 copies, in the concurrency group `helmcast-radar`. Its first job starts
  `forecast.yml`.
- **`forecast.yml`, the near forecast** (SeaWise B-413's fix): the gate, the
  radar forecast to 9 hours, wind and cloud, and the starts of the two tiers below,
  in a group of its own, `seawise-radar-forecast`, so its render ticks (about one
  in four, up to about a quarter of an hour) never hold the next measured run back.
- **`forecast-regional.yml` and `forecast-far.yml`**, the tiers, each started by
  `forecast.yml` and each in its own group, under its own prefix on R2.

**Why two, and why only now.** Until B-413's fix the forecast ran inside
`radar.yml`: GitHub Pages, the first host, took whole sites, so a forecast
deployed from another workflow would have published a site without the measured
frames. Render ticks then ran 14 to 27 minutes against the 15-minute timer, and
the measured radar waited behind them, now and then past the app's 30 minutes
(B-413). GitHub Pages was retired (SeaWise D-451: no App Store build since 1.0
(13) and no Android build read it), which freed the split. Its last site is taken
down by hand, a repository setting, in the same sitting as the push that brought
the split live, so no reader is left with frozen pictures.

**One bucket, two publishers.** Each owns its own folders (`layers.py`):
`radar.yml` `observed/`, `lightning/` and `nowcast/`; `forecast.yml` the files in
the bucket's root (the forecast frames and `manifest.json`), `wind/` and `cloud/`;
the tiers their prefixes. `publish_r2.py --layers measured|forecast` lists,
puts, deletes and checks only its owner's keys, so neither publish can delete a
set of the other's that a phone is loading, or put an older copy of the other's
manifest back (`test_publish_r2.OwnersOfOneBucket` pins each exclusion). A key
under a folder nobody owns is left alone by both.

**Two caches.** Each workflow carries its own folder between runs in the
Actions cache: `helmcast-measured-…` the measured layers, `helmcast-forecast-…`
the forecast's. Neither prefix matches the other's keys. `helmcast-radar-…`
names only the one workflow's carries from before the split, which held every
layer, and nothing saves under it any more: each workflow falls back to it only
while it has no carry of its own. So the first runs after the split restore the
one workflow's last carry, `layers.py --keep` drops the other workflow's half of
it before anything is drawn, and once those old carries are evicted an empty
restore is said again.

## Rules that are not negotiable

- **A frame that could not be rendered is absent from the manifest**, never
  replaced by a neighbouring hour. The app has to be able to say "no frame for
  this hour" rather than show 3 PM's weather under a 6 PM label.
- **The manifest carries the model run time**, so the app can show how old the
  forecast is. Six hours of outlook from a run that stopped updating four
  hours ago is not six hours of outlook.
- **Below 15 dBZ is transparent** (`render.RAMP`'s first stop, on Jason's
  ruling D-63; the measured, nowcast and forecast frames alike). Drizzle nobody
  can feel must not paint the bay green.
- **Bilinear sampling, and a soft outer edge.** This started as
  nearest-neighbour on the theory that smoothing invents gradients the model
  did not produce. That was wrong. Reflectivity is a continuous field sampled
  every 3 km, and hard square cells assert a sharp boundary exactly where the
  model is least certain — a storm edge is not a 3 km square. The colour
  *bands* stay discrete, so nothing is invented about intensity; only the shape
  is smoothed.

## It is a model, not a measurement

HRRR is 3 km. It will show a squall line crossing the bay, and it will
sometimes put that line in the wrong place or an hour off. It gets the same
treatment as every other forecast in this app: its own palette, labelled as
forecast, never blended into the measured half of the timeline.


## observed.py — the measured half

`render.py` draws the forecast frames. `observed.py` draws the **measured**
ones, from NOAA MRMS composite reflectivity, and exists because of a look
rather than a gap in the data.

The measured radar used to be NOAA's nowCOAST WMS: someone else's pre-drawn
tiles, painted nearest-neighbour with hard colour bands. At the zoom a boater
uses it read as a grid of coloured squares. That is not a resolution problem —
a sharper source would only have given sharper squares — it is a rendering
problem, and the fix was already in this directory. `observed.py` imports
`render.colourise` unchanged and gets the same cubic sampling, continuous ramp
and soft edge that made the forecast frames stop looking broken.

Two things fall out of that beyond the picture:

- **The palettes cannot drift.** They used to be matched by hand, and when they
  drifted rain appeared to thin out exactly at "now" as the scrubber crossed
  over. One renderer means one ramp and one floor.
- **Frames are regional cells, not one national picture.** That was the first
  version and it failed at the only zoom that matters: a 35-mile view out of a
  country-wide frame is 46 pixels. Cells are 5 x 4 degrees at 2400 px, 25 of
  them over the coasts, the Great Lakes and the Gulf bays, so the same view is
  269 px and reads clean — and a cell is ~75 KB against the national frame's
  400 KB.

Frames are 256-colour PNGs: 398 KB against 1,593 KB for RGBA, and
indistinguishable side by side, because the picture only ever contains ramp
colours at a fixed set of alphas.

```bash
python observed.py --out public/observed      # 13 steps x 25 cells, 2 hours
python observed.py --only florida-ne --limit 1   # one cell, for checking a place
python prune.py --dir public/observed         # drop anything the manifest dropped
```

Frames already on disk are reused, so a ten-minute run pulls one new frame
rather than re-rendering the lot.

**Where no radar sees** (`coverage_mask.py`, SeaWise B-33 item 2). MRMS writes -99
where a radar looked and found no echo and -999 where no radar looks; the
pictures draw both clear, so a sampled picture cannot tell dry water from water
nobody watches (on 2026-10-26 at 15:06Z, 85% of the gulf-central cell). Each
close and wide cell therefore gets a mask, drawn from the newest step the run
read: its picture's size and pixels, grey at alpha 255 where no radar sees,
clear elsewhere, 0.5 to 3 KB as a two-colour PNG. A mask is named by what it
shows, `{cell}-coverage-{digest}.png`, a digest of the blind cells under its own
box, and NOAA's no-coverage area hardly moves, so most runs name the files
already there and draw and upload nothing; when it moves, only the cells over
it are drawn again (an hour's change on 2026-10-26 renamed 1 of 63). The
manifest names them under `coverage` (a key the installed builds ignore), with
the time of the step they were read from, never an older step's; a mask it
stops naming stays under `coverage.replaced` for 70 minutes, for a phone still
on the last manifest. The app's rain reading is to answer "inconclusive", never
"dry", where one is painted.

**Whether Canada's feed is in** (`canada.py`, SeaWise B-345). The app counts
Canada's radars as seeing the water within 145 km of them (B-341), but MRMS
lost their feed for five months in 2023, and in such an outage water near the
border stays inside a NOAA radar's 460 km reach, so no mask catches it. Each
run reads 263 witness points on the newest step: water near eight Canadian
radars, more than 500 km from every NOAA radar, which only a Canadian radar can
mark covered. A radar is present when half its points or more read covered; the
feed is in when at most one of the eight is absent. The manifest says so under
`canada` (`observedTime`, `inMosaic`, and each witness by its ECCC id), a key the
installed builds ignore; with no block nothing is known. On NOAA's own files it
read out at four moments inside the 2023 outage and in at four outside it.

## publish_r2.py — publishing to Cloudflare R2

Since 2026-10-04 (SeaWise D-199) every run copies what it drew into the R2
bucket `seawise-radar`, served at `https://radar.seawiseweather.com`. The app
reads that address from 1.1; since B-413's fix it is the only host (D-451).

- **Its own jobs**: in `radar.yml`, `r2-measured` (the measured frames and
  lightning, as soon as they are drawn) and `r2-nowcast` (the same with the new
  nowcast, or the measured files again when the nowcast job failed); in
  `forecast.yml`, `r2-forecast`. Each takes the files its drawing job handed on
  as an artifact, and a failure leaves the run green with an error line.
  **They must stay short:** each workflow runs one run at a time, so its next
  run waits for them (for `radar.yml`, the next measured frame). Each call has a
  5 s connect and 10 s read timeout and one retry, a publish stops at a 120 s
  deadline before its next stage, and each job has a 4-minute timeout.
- **Whose keys:** `--layers measured` or `--layers forecast` (`layers.py`): the
  publish sees only its owner's keys in the bucket and in its site, and says so
  if the site holds another owner's files (it never publishes them).
- **The order:** changed frames, then the manifests and `lightning/index.json`
  only if every frame landed, then deletes. "Changed" is by content (R2's ETag
  is the MD5 of a single-part upload), never by size or time.
- **The check:** after each publish the bucket is listed again and must hold
  the run's files and nothing else but what the rules below keep on purpose (a
  held layer, a file the keep rule keeps, a delete left for the next run).
- **Safety:** it refuses a measured site without `observed/manifest.json` and a
  forecast site without the forecast's `manifest.json`. It never
  takes R2 back in time (SeaWise B-331): a layer whose pointer R2 holds newer is
  left as R2 has it, and a delete goes only where the prune's keep rule, judged
  on R2's own listing, would remove it (`lightning/`, which has no keep rule,
  deletes what the site lacks while the site holds its index). A layer the site lacks, R2 holding its
  pointer, is held as R2 has it (SeaWise B-346): no step deletes a layer's
  folder, so that happens only while a site regrows after a cache restore that
  found nothing (the measured site lacking its nowcast for a run, the forecast
  site its cloud or wind until NOMADS gives them), and R2 then keeps its last
  copy of that layer until the site has its own. (Until batch 13 it refused a
  site without the forecast's `manifest.json`, or under half the bucket's files,
  which held all of R2 for about an hour after a cache loss; and a layer the site
  lacked was dropped. Until B-413's fix `site_check.py` also kept a site lacking a
  layer off GitHub Pages; it went with Pages.)
- **Retiring a layer** (the renderer no longer drawing one) takes two hand steps,
  or it never leaves: take its folder out of `layers.OWNERS` (and its keep rule
  out of `KEEP_RULES`), and delete its folder from R2 by hand (R2 holds a layer
  the site lacks, and no publish touches a folder nobody owns).
- **Deletes** are one `DeleteObject` per key: free on R2, and no body checksum.
- **Secrets:** `R2_ENDPOINT` (the account's S3 endpoint,
  `https://<account id>.r2.cloudflarestorage.com`, with no bucket on the end),
  `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` (a token for this bucket only,
  Object Read & Write), given to the publish step alone; spaces and line breaks
  around a pasted value are ignored. Without them the jobs print a warning and
  publish nothing.
- **Cache headers:** manifests and the lightning index `max-age=60`, everything
  else `max-age=600`. Cloudflare's cache rule for the hostname tells browsers to
  respect them (the zone's default would stretch them to four hours).

```bash
python -m unittest test_publish_r2 test_layers     # against an in-memory bucket
R2_ENDPOINT=... R2_ACCESS_KEY_ID=... R2_SECRET_ACCESS_KEY=... \
  python publish_r2.py --dir public --layers measured   # by hand, with the token's keys
```

Its packages are pinned in `requirements-r2.txt`, installed only in its jobs.

## The far tier — hours 9 to 15, for a twelve-hour view

`forecast-far.yml` (SeaWise D-447, D-448; `far.py`) draws HRRR's leads f09:15
to f15 every 15 minutes, the same 3 km, 15-minute pictures as the near tier,
so the app can show twelve hours ahead: the close cells and national frame,
the regional pictures, and wind and cloud hourly f07 to f15 (f07 to f09 also
fill the last hours of today's six-hour view, which today say "No wind
published for this hour"). f15 rather than f14 keeps twelve hours for every
run up to the app's three-hour stale bound.

- **Its own workflow and concurrency group**: a group holds its next start
  until every job of a run has ended, so ten more minutes an hour inside the
  near forecast's or the measured radar's group would hold them back (B-413).
- **Started by a check, not a guess.** f15 lands 7 to 12 minutes after f09, so
  every tick `forecast.yml`'s forecast job runs `far_gate.py`: does R2's far
  manifest need drawing by `gate.decide`'s own test (a newer run, a short set, a
  changed layout or colour rule), and, asked only then, has NOMADS the near
  run's f15 (`wrfsubhf15` and `wrfsfcf15`)? Both yes:
  `gh workflow run forecast-far.yml -f run=…`. A manifest it cannot read, or
  NOMADS not answering, is a `::warning::` in the run's summary.
  The far workflow asks again at its start, so a second start draws nothing
  twice. The far manifest is read from `radar.seawiseweather.com` past the
  edge cache with a User-Agent of its own: Cloudflare refuses Python's default
  one with a 403 ("error code: 1010").
- **One download per lead.** Every product reads NOMADS through one local copy
  of each answer (`grib_cache.py`, set by `HRRR_CACHE_DIR` in the far job
  alone), so the regional pictures and the whole hours' wind and cloud read the
  bytes the close cells fetched. The near tier's jobs never set it.
- **Under `forecast-far/` on R2**, a manifest per layer: `manifest.json`
  (`"tier": "far"`, `leadRange`, `runTime`), `regional/` (`"tier": "regional"`),
  `wind/`, `cloud/`. Neither main publish owns `forecast-far/` (`layers.TIERS`).
- **No carry in the Actions cache** (pip's own cache aside). Each run draws its
  whole set into a fresh folder; `publish_r2.py` judges every delete on R2's
  own listing with `KEEP_RULES`, which keeps a set 135 minutes from its
  replacement, and is given ten minutes (`--deadline 600`), not the main
  workflow's two: nothing waits on this group, and each run puts its whole set
  under new names.
- **What it costs the main publishes:** they list the whole bucket and drop
  the keys they do not own afterwards, the far tier's among them: about seven
  more list requests each time a publish lists (twice), a second or two in all
  (an estimate). A folder-by-folder listing that
  skipped them was built and set aside: it was a listing mode R2 had never
  answered these publishes, and a fault in it during a lost carry could have
  put an older manifest back (SeaWise D-449 item 11).

```bash
HRRR_RUN=2026120413 HRRR_CACHE_DIR=/tmp/hrrr python render.py --leads far --out out/forecast-far
HRRR_RUN=2026120413 HRRR_CACHE_DIR=/tmp/hrrr python render.py --leads far --regional --out out/forecast-far/regional
HRRR_RUN=2026120413 HRRR_CACHE_DIR=/tmp/hrrr python wind.py --leads far --out out/forecast-far/wind
HRRR_RUN=2026120413 HRRR_CACHE_DIR=/tmp/hrrr python cloud.py --leads far --out out/forecast-far/cloud
python far_gate.py --run 2026120413                 # would the far tier be drawn now?
```

On a Mac the renderer's worker pool spawns rather than forks, and its workers
then see no grid (SeaWise L-292, L-359): run these on Linux, as the runner
does, or through a wrapper that hands each worker the lead's arrays (the
12-hour lane's dry run, 2026-12-04).
