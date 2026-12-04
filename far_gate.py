"""Whether the far tier needs drawing, and for which run (SeaWise 12-hour radar, D-447; plan section 3.3).

Asked every tick by radar.yml's forecast job, after the near tier's own render, and asked again by
forecast-far.yml at its own start, so a second start for the same run (two ticks, one queued behind the
other) draws nothing twice. The decision is `decide_far`, pure and pinned by `test_far_gate.py`; this
file's `main` only gathers its inputs.

Two questions, and the far tier is drawn only when both answer yes:

1. **Has NOMADS published the run's last far files?** `wrfsubhf15` (leads 14:15 to 14:45) and
   `wrfsfcf15` (f15: the radar's last lead, and wind and cloud). f15 lands 7 to 12 minutes after f09,
   the near tier's last lead (measured 2026-12-04, the plan's section 2), so the far job cannot start
   with the near one; usually it starts at the end of the near job's own render tick, else on the next.
2. **Does the far manifest need drawing again, by `gate.decide`'s own test?** A newer run, a short set
   (a lead NOMADS skipped is retried at the next tick), a changed cell layout or a changed colour rule,
   so a restyle that redraws the near tier redraws the far tier too. The far manifest is read from R2
   past the edge cache (a fresh query, as the app's `freshQuery()` asks), never from a cache.

The run is the near tier's (`--near-manifest`, the forecast job's own site after its render; or `--run`,
which forecast-far.yml takes from the dispatch; or, run by hand with neither, R2's near manifest): both
tiers draw one run, and the app pairs a far set with the near set within an hour of its run.

**Never a crash, never a guess.** NOMADS not answering, the far manifest unreadable (anything but a 404,
which means nothing is published yet), no near run known, or a far set holding a newer run than the near
tier's (never rolled back) each draw nothing, and the next tick asks again.

Writes `draw=true` or `draw=false`, and `run=YYYYMMDDHH` when the run is known, to $GITHUB_OUTPUT, and
always exits 0: the workflows read `draw`, so a check that broke writes nothing and nothing is drawn.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

import far
import gate

# The far manifest could not be read (not a 404): nothing is decided on it.
UNREADABLE = object()

# Short: radar.yml's forecast job waits for this check, and the next run of the measured radar waits for
# that job (B-413). Two NOMADS indexes and one manifest, at most about half a minute when all are slow.
TIMEOUT_S = 10


def decide_far(far_published, want_cells, style, run, f15, expected_frames):
    """(draw, reason).

    `far_published` is R2's far manifest, None when R2 has none (a 404), or UNREADABLE; `run` the near
    tier's run as YYYYMMDDHH, or None; `f15` True when NOMADS lists both of the run's f15 indexes, False
    when it does not yet, None when it did not answer; `want_cells`, `style` and `expected_frames` as
    `gate.decide` takes them, for the far tier's leads.
    """
    if not far.is_run(run):
        return False, "no near run known: nothing to draw the far hours from"
    if f15 is None:
        return False, "NOMADS did not answer; asked again next tick"
    if not f15:
        return False, f"NOMADS has not published run {run}'s f15 yet"
    if far_published is UNREADABLE:
        return False, "the far manifest could not be read; asked again next tick"
    if far_published is not None:
        have = gate.run_key(far_published.get("runTime") or "0000-00-00T00")
        if have > run:
            return False, f"the far tier holds run {have}, newer than the near tier's {run}: never rolled back"
    return gate.decide(far_published, want_cells, style, run, expected_frames)


def fresh(url, now=None):
    """The URL with a query no edge cache has seen this second."""
    return f"{url}?t={int(now if now is not None else time.time())}"


def read_manifest(url, opener=urllib.request.urlopen):
    """A manifest from R2's host past the edge cache: the parsed JSON, None for a 404, or UNREADABLE."""
    req = urllib.request.Request(fresh(url), headers={"User-Agent": far.USER_AGENT})
    try:
        with opener(req, timeout=TIMEOUT_S) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return None
        print(f"far gate: {url} answered {err.code}")
        return UNREADABLE
    except Exception as err:  # noqa: BLE001 - a network fault or a bad body is no answer
        print(f"far gate: reading {url} failed: {err}")
        return UNREADABLE


def published(urls, opener=urllib.request.urlopen):
    """True when NOMADS serves every URL, False when it says one is missing (404), None when it did not answer."""
    missing = False
    for url in urls:
        try:
            with opener(urllib.request.Request(url), timeout=TIMEOUT_S) as resp:
                resp.read(1)
        except urllib.error.HTTPError as err:
            if err.code == 404:
                missing = True
                continue
            print(f"far gate: NOMADS answered {err.code} for {url}")
            return None
        except Exception as err:  # noqa: BLE001
            print(f"far gate: NOMADS did not answer for {url}: {err}")
            return None
    return not missing


def last_file_minutes():
    """Lead minutes whose files hold the far tier's last leads: the last sub-hourly file and the last hourly one."""
    last = max(far.RADAR_MINUTES)
    return sorted({last - 15, last, max(far.FIELD_MINUTES)})


def near_run(args):
    """The near tier's run as YYYYMMDDHH, or None: `--run`, else `--near-manifest`, else `--near-url`."""
    if far.is_run((args.run or "").strip()):
        return args.run.strip()
    if args.near_manifest:
        try:
            with open(args.near_manifest) as f:
                return far.run_of(json.load(f).get("runTime"))
        except (OSError, ValueError, AttributeError) as err:
            print(f"far gate: no near manifest at {args.near_manifest}: {err}")
            return None
    if args.near_url:
        manifest = read_manifest(args.near_url)
        if isinstance(manifest, dict):
            return far.run_of(manifest.get("runTime"))
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="", help="the near tier's run, YYYYMMDDHH")
    ap.add_argument("--near-manifest", default="", help="the near tier's manifest on disk, for its run")
    ap.add_argument("--near-url", default="", help="the near tier's manifest on R2, for its run when no other")
    ap.add_argument("--far-url", default=far.MANIFEST_URL)
    args = ap.parse_args()

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cells as layout
    import render

    run = near_run(args)
    f15 = None
    if far.is_run(run):
        f15 = published([render._url(run[:8], int(run[8:10]), m, ".idx") for m in last_file_minutes()])
    want = gate.cells_wanted(layout)
    far_published = read_manifest(args.far_url) if f15 else None
    draw, reason = decide_far(far_published, want, gate.style_now(render), run, f15,
                              len(far.RADAR_MINUTES) * len(want))
    print(f"far gate: {'draw' if draw else 'skip'}: {reason}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"draw={'true' if draw else 'false'}\n")
            if far.is_run(run):
                f.write(f"run={run}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
