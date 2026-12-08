"""Whether the far tier needs drawing, and for which run (SeaWise 12-hour radar, D-447; plan section 3.3).

Asked every tick by forecast.yml's forecast job, after the near tier's own render, and asked again by
forecast-far.yml at its own start, so a second start for the same run (two ticks, one queued behind the
other) draws nothing twice. The decision is `decide_far`, pure; `check` gathers its inputs through the
network functions it is given; both are pinned by `test_far_gate.py`, and `main` only wires them up.

Two questions, and the far tier is drawn only when both answer yes:

1. **Does the far manifest need drawing again, by `gate.decide`'s own test?** A newer run, a short set
   (a lead NOMADS skipped from the close cells or the national frame is retried at the next tick; the
   regional pictures, wind and cloud come again with the next run, as the near tier's do), a changed
   cell layout or a changed colour rule, so a restyle that redraws the near tier redraws the far tier
   too. The far manifest is read from R2 past the edge cache (a fresh query, as the app's `freshQuery()`
   asks), never from a cache. Asked first: about three ticks in four the set is current, and then NOMADS
   is not asked at all, so its slowness stays off the main workflow's path.
2. **Has NOMADS published the run's last far files?** `wrfsubhf15` (leads 14:15 to 14:45) and
   `wrfsfcf15` (f15: the radar's last lead, and wind and cloud). f15 lands 7 to 12 minutes after f09,
   the near tier's last lead (measured 2026-12-04, the plan's section 2), so the far job cannot start
   with the near one; usually it starts at the end of the near job's own render tick, else on the next.

The run is the near tier's (`--near-manifest`, the forecast job's own site after its render, and then
nothing else; or `--run`, which forecast-far.yml takes from the dispatch; or, with neither, R2's near
manifest, `--near-url`): both tiers draw one run, and the app pairs a far set with the near set within an
hour of its run.

**Never a crash, never a guess.** NOMADS not answering, the far manifest unreadable (anything but a 404,
which means nothing is published yet), no near run known, or a far set holding a newer run than the near
tier's (never rolled back) each draw nothing, and the next tick asks again. An unreadable answer is said as
a `::warning::`, so a far tier that stalls (R2's host refusing a runner, NOMADS down) shows in the run's
summary, not only in its log.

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

# Short: forecast.yml's forecast job waits for this check, and the next forecast run waits for that job (the
# measured radar no longer does, B-413's fix). Per socket wait, not per request; the bound that holds is the step's
# own two minutes.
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
        print(f"::warning::far gate: {url} answered {err.code}; nothing is decided on it (SeaWise D-447)")
        return UNREADABLE
    except Exception as err:  # noqa: BLE001 - a network fault or a bad body is no answer
        print(f"::warning::far gate: reading {url} failed: {err}; nothing is decided on it (SeaWise D-447)")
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
            print(f"::warning::far gate: NOMADS answered {err.code} for {url}; asked again next tick")
            return None
        except Exception as err:  # noqa: BLE001
            print(f"::warning::far gate: NOMADS did not answer for {url}: {err}; asked again next tick")
            return None
    return not missing


def last_file_minutes():
    """Lead minutes whose files hold the far tier's last leads: the last sub-hourly file and the last hourly one."""
    last = max(far.RADAR_MINUTES)
    return sorted({last - 15, last, max(far.FIELD_MINUTES)})


def near_run(args, read_fn=None):
    """The near tier's run as YYYYMMDDHH, or None: `--run`, else `--near-manifest` (and then nothing else), else
    `--near-url`."""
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
        manifest = (read_fn or read_manifest)(args.near_url)
        if isinstance(manifest, dict):
            return far.run_of(manifest.get("runTime"))
    return None


def check(args, layout, style, index_url, published_fn=None, read_fn=None):
    """(draw, reason, run): the whole decision, its network reached only through the functions given.

    `layout` is `cells` (the far tier draws the near tier's close cells and national frame), `style` the colour
    rule the code holds (`gate.style_now`), `index_url(run, minutes)` a NOMADS index's address. R2 is asked
    first; NOMADS only when R2's far set would be drawn were f15 out.
    """
    published_fn = published_fn or published
    read_fn = read_fn or read_manifest
    want = gate.cells_wanted(layout)
    expected = len(far.RADAR_MINUTES) * len(want)
    run = near_run(args, read_fn)
    if not far.is_run(run):
        return decide_far(None, want, style, None, None, expected) + (None,)
    far_published = read_fn(args.far_url)
    draw, reason = decide_far(far_published, want, style, run, True, expected)
    if not draw:
        return draw, reason, run
    f15 = published_fn([index_url(run, m) for m in last_file_minutes()])
    return decide_far(far_published, want, style, run, f15, expected) + (run,)


def write_output(path, draw, run):
    """`draw=` and, when the run is known, `run=` for the workflow's next steps."""
    if not path:
        return
    with open(path, "a") as f:
        f.write(f"draw={'true' if draw else 'false'}\n")
        if far.is_run(run):
            f.write(f"run={run}\n")


def parser():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default="", help="the near tier's run, YYYYMMDDHH")
    ap.add_argument("--near-manifest", default="", help="the near tier's manifest on disk, for its run, and nothing else")
    ap.add_argument("--near-url", default=far.NEAR_MANIFEST_URL,
                    help="the near tier's manifest on R2, for its run when neither of the above is given")
    ap.add_argument("--far-url", default=far.MANIFEST_URL)
    return ap


def main(argv=None):
    args = parser().parse_args(argv)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cells as layout
    import render

    draw, reason, run = check(args, layout, gate.style_now(render),
                              index_url=lambda r, m: render._url(r[:8], int(r[8:10]), m, ".idx"))
    print(f"far gate: {'draw' if draw else 'skip'}: {reason}")
    write_output(os.environ.get("GITHUB_OUTPUT"), draw, run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
