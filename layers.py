#!/usr/bin/env python3
"""Which workflow owns which keys in the one R2 bucket (SeaWise B-413, D-451). Standard library only.

Until B-413's fix one workflow, `radar.yml`, drew every layer into one `public/` and published it whole: GitHub
Pages took whole sites, so the forecast had to ride in the measured radar's run, and its render ticks held the next
measured run back. With Pages retired (D-451) the near forecast has a workflow of its own, `forecast.yml`, and
two workflows publish to the same bucket. Each publish lists the bucket and deletes what its keep rules do not
keep, so each must see only its own keys: a measured publish that saw the forecast's keys could delete a set a
phone is loading, and a forecast publish that saw the measured keys could put an older measured manifest back.

So every key has one owner, by its folder (a key with no folder is in the site's root, the near forecast's):

  - `measured` (`radar.yml`): `observed/`, `lightning/`, `nowcast/`.
  - `forecast` (`forecast.yml`): the root's files (the forecast frames and their `manifest.json`), `wind/`, `cloud/`.
  - the regional and far tiers (`forecast-regional.yml`, `forecast-far.yml`) publish under `--prefix` and touch
    nothing else; their folders are owned by neither main publish.

A key under a folder nobody owns is left alone by every publish: nothing deletes it and no check counts it. That is
deliberate (a new layer is never taken by a publish that forgot it); retiring a layer is a hand step (README).

`publish_r2.py --layers measured|forecast` lists, puts, deletes and checks only that owner's keys, and drops from the
site any file another owner holds (said as a warning). This script's `--keep` does the same to a carried folder
before a run draws into it: while a workflow has no carry of its own (its first run after the split), its restore
falls back to the last carry of the one workflow before the split (`helmcast-radar-…`, which held every layer); each
keeps only its own layers of it, so neither carries the other's files for ever. It always exits 0 and the step is continue-on-error: a broken
tidy only leaves extra files on the runner, which `publish_r2.py` never publishes.
"""
import argparse
import os
import shutil
import sys

# Owner -> the folders it publishes, "" standing for the files in the site's root. One fact, used by publish_r2.py and
# by the tidy below; test_layers pins it against publish_r2.KEEP_RULES, and test_workflow (KeepRuleTests) against
# each workflow's prune lines.
OWNERS = {
    "measured": ("observed/", "lightning/", "nowcast/"),
    "forecast": ("", "wind/", "cloud/"),
}

# The tiers' prefixes, each its own workflow's (`--prefix`): owned by neither main publish.
TIERS = ("forecast-regional/", "forecast-far/")


def folder_of(key):
    """The top folder of a key, ending in '/', or '' for a file in the site's root."""
    return key.split("/", 1)[0] + "/" if "/" in key else ""


def owns(owner, key):
    """True when `owner`'s publish may list, put, delete or check `key`."""
    return folder_of(key) in OWNERS[owner]


def keep_only(root, owner):
    """Remove from `root` every top-level file and folder `owner` does not own; returns {folder: files removed}."""
    removed = {}
    if not os.path.isdir(root):
        return removed
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if os.path.isdir(path) and not os.path.islink(path):
            folder = name + "/"
            if folder in OWNERS[owner]:
                continue
            removed[folder] = sum(len(files) for _, _, files in os.walk(path))
            shutil.rmtree(path)
        else:
            if "" in OWNERS[owner]:
                continue
            removed[""] = removed.get("", 0) + 1
            os.remove(path)
    return removed


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--keep", required=True, choices=sorted(OWNERS))
    args = ap.parse_args(argv)
    try:
        removed = keep_only(args.dir, args.keep)
    except OSError as err:  # a tidy that broke leaves extra files on the runner; publish_r2.py never publishes them
        print(f"::warning::could not keep only the {args.keep} layers in {args.dir}: {err}")
        return 0
    if removed:
        said = ", ".join(f"{folder or 'the root'} ({n} files)" for folder, n in sorted(removed.items()))
        print(f"kept only the {args.keep} layers in {args.dir}; removed another workflow's {said} (SeaWise B-413)")
    elif not os.path.isdir(args.dir):
        print(f"{args.dir} is not there (the restore found nothing): nothing to keep or remove")
    else:
        print(f"{args.dir} holds only the {args.keep} layers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
