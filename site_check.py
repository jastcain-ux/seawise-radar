#!/usr/bin/env python3
"""Is this a whole site, every layer's pointer in it? (SeaWise B-346.) Standard library only.

GitHub Pages takes whole sites: each deploy replaces the last. When a run's
cache restore finds nothing (GitHub's cache down, or every carry evicted),
`public/` starts empty, and the measured job's site holds the measured frames
and lightning but no forecast, cloud, wind or nowcast. Deployed, it took those
layers off Pages until `deploy-full`; and when the forecast could not be drawn
that run (NOMADS down) the full site lacked them too, run after run. So each
Pages deploy first asks this: a site missing any layer's pointer is not
deployed, and Pages keeps its last whole site (Jason's "Keep last good", D-354
(3)). R2 needs no such step: publish_r2.py holds a layer the site lacks exactly
as R2 has it.

A run that restored a whole site's carry has every layer, so this never holds a
deploy back there. It acts only while a site regrows from nothing: the run
whose restore was empty, and the runs after it that restore its partial carries
until a render fills the missing layer (a wind or cloud layer that failed to
draw then waits for the next hour's forecast, about 75 minutes at most; the
build reader's S1, put to Jason).

Says a site that lacks a layer as an `::error::` line, so a Pages freeze that lasts shows red in every run's
summary (the promise-check reader's note), and writes `whole=true` or `whole=false` to $GITHUB_OUTPUT. It always
exits 0. The workflow deploys unless it reads "false", so a check that broke never holds Pages back (as the carry
check, B-331).
"""
import argparse
import os
import sys

# Every layer's pointer, as a whole site holds it. publish_r2.pointer_of names the same keys; test_site_check pins
# the two together.
LAYERS = (
    "manifest.json",           # the radar's forecast, in the site's root
    "observed/manifest.json",  # measured
    "nowcast/manifest.json",
    "cloud/manifest.json",
    "wind/manifest.json",
    "lightning/index.json",
)


def missing(root, layers=LAYERS):
    """The pointers `root` lacks, in LAYERS' order."""
    return [k for k in layers if not os.path.isfile(os.path.join(root, *k.split("/")))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    lacks = missing(args.dir)
    if lacks:
        print(f"::error::this site lacks {', '.join(lacks)}: GitHub Pages keeps its last whole site this run; "
              "R2 holds those layers as it has them (SeaWise B-346)")
    else:
        print("every layer's pointer is here")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"whole={'false' if lacks else 'true'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
