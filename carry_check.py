#!/usr/bin/env python3
"""Did forecast.yml's carry land? (SeaWise B-331.) Standard library only.

`actions/cache/save` only warns when a save fails. When the forecast job's
carry is lost after a new forecast was drawn, the next run restores an older
carry, finds that forecast missing and draws it again: a slower tick, never an
older forecast on R2 (publish_r2.py never takes R2 back to an older state, and
keeps every set a phone may hold by R2's own listing). Until GitHub Pages was
retired (SeaWise D-451) a lost carry also kept that run's site off Pages, which
took whole sites. So the forecast job asks GitHub's cache list for the carry's
exact key, saves once more under another key when it is not there, asks again,
and when that one is not there either says so in the run's summary.

Writes `found=true`, `found=false` or `found=unknown` to $GITHUB_OUTPUT.
"false" only when GitHub answered and the key was in none of its answers,
asked TRIES times WAIT_S apart (a save may take a moment to be listed);
"unknown" when GitHub never answered, which the workflow treats as found:
a broken check never costs a second save for nothing, nor a warning.

The token is GH_TOKEN's, read here and sent only to api.github.com.
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

TRIES = 4
WAIT_S = 5.0
API = "https://api.github.com"


def listed(repo, key, token, opener=urllib.request.urlopen):
    """True when GitHub's cache list holds exactly `key` (its `key` filter is a prefix match)."""
    url = f"{API}/repos/{repo}/actions/caches?" + urllib.parse.urlencode({"key": key, "per_page": 100})
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "seawise-radar carry check",
    })
    with opener(req, timeout=15) as resp:
        body = json.load(resp)
    return any(c.get("key") == key for c in body.get("actions_caches", []))


def find(repo, key, token, opener=urllib.request.urlopen, tries=TRIES, wait_s=WAIT_S, sleep=time.sleep, log=print):
    """"true", "false" or "unknown" (see the module's note)."""
    answered = False
    for attempt in range(tries):
        if attempt:
            sleep(wait_s)
        try:
            if listed(repo, key, token, opener):
                return "true"
            answered = True
        except Exception as err:  # one line, then the next try
            log(f"asking GitHub's cache list for {key} failed: {err}")
    return "false" if answered else "unknown"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="owner/name")
    ap.add_argument("--key", required=True)
    args = ap.parse_args()
    token = os.environ.get("GH_TOKEN", "")
    found = find(args.repo, args.key, token) if token else "unknown"
    if found == "true":
        print(f"carry {args.key} is in the cache")
    elif found == "false":
        print(f"::warning::the carry {args.key} is not in the cache: its save failed (SeaWise B-331)")
    else:
        print(f"::warning::could not ask GitHub whether the carry {args.key} landed; going on as if it had")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"found={found}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
