#!/usr/bin/env python3
"""Publish a workflow's layers into Cloudflare R2, behind radar.seawiseweather.com (SeaWise D-199).

R2 is the radar's one host since GitHub Pages was retired (D-451): every App Store build since 1.0 (13) and every
Android build reads it. Two workflows publish to the same bucket since B-413's fix: `radar.yml` the measured frames,
lightning and the nowcast, `forecast.yml` the near forecast, wind and cloud. Each passes `--layers` with its own name
and touches only the keys it owns (`layers.py`): its listing, its puts, its deletes and its closing check see nothing
else, and a file of another owner's in its site is never published (a warning says so). The regional and far tiers
publish under `--prefix` (below) and touch nothing else.

**It must stay short.** Each workflow runs one run at a time, so however long these jobs take, its next run waits
that long; for `radar.yml` that is the next measured frame, and a measured frame past 30 minutes is one the app
throws away. So every call has a short timeout and one retry, the whole publish has a deadline (DEADLINE_S), and the
jobs a timeout of their own. A slow or down R2 costs a run about a minute or two. (The far tier's workflow,
`forecast-far.yml`, has a concurrency group of its own that nothing waits on, and each of its runs puts its whole set
under new names, so a short deadline there could only stop it ever landing on a slow R2: it passes `--deadline 600`,
SeaWise D-449.)

The order is the point (the R2 plan's BLOCKER). A manifest names the frames the
app will ask for, and Cloudflare holds a 404 at the edge for minutes, so a
manifest must never land before the frames it names:

  1. every frame (anything that is not a pointer) that differs from R2's copy;
  2. only if all of them landed, inside the deadline, the pointers: each
     `manifest.json` and `lightning/index.json`;
  3. last, and only if those landed, whatever R2 holds that the site no longer does.

The first failure stops the run, so a failed or late frame never lets a pointer
or a delete through, and the next run carries on from what landed. "Differs" is
decided by content, never by size or time: R2's ETag for a single-part upload is
the file's MD5 (checked against radar.seawiseweather.com on 2026-10-04), and
every upload here is single part. A check at the end lists the bucket again and
fails unless it holds this run's files, and nothing else but what the rules
below keep on purpose (a held layer, a file the keep rule keeps, a delete left
for the next run).

Without its three secrets it says so and does nothing, so the workflow can carry
this before the bucket exists.

**R2 is never taken back to an older state (SeaWise B-331).** The site comes
from the Actions cache, and `actions/cache/save` only warns when a save fails:
the next run then restores an older carry, and copying that site would put an
older manifest over the one phones hold and delete the newest set they are
loading. So, layer by layer (each directory with a pointer of its own):

  - **A pointer never goes back.** Where R2's pointer is newer than the site's
    (by its own `generatedAt`), that layer is left exactly as R2 has it: nothing
    put, nothing deleted there. A later publish with a newer render moves it on.
  - **A delete never takes what the prune would keep.** The prune's own keep
    rule (`KEEP_RULES`, the workflows' prune lines; test_workflow pins the two
    together) is judged again on R2's own listing, with what R2's manifest names
    kept for this publish too. So a set the site never had, because its cache
    lost it, is kept on R2 for the same 135 minutes from its replacement as a
    set the cache had.

  - **A layer the site lacks is held (SeaWise B-346).** Where R2 holds a
    layer's pointer and the site does not, that layer is left exactly as R2
    has it. No step deletes a layer's folder of its own owner's, so a run that
    restored a whole carry has every layer it owns; one is missing only while a
    site regrows from an empty restore (the cache down or evicted): the
    measured stage has no nowcast yet, or a forecast job could not draw cloud or
    wind, and the runs after restore those partial carries until a render fills
    them (the build reader's S2). Until batch 13 that layer went, as Pages dropped
    it, and a guard refused any site under half the bucket's files, which held all
    of R2, measured frames included, for about an hour while the carry regrew. The
    keep rule above makes a smaller site safe, so that guard is gone.

A directory with no keep rule (`lightning/`) deletes as before, while the site
holds its pointer.

**A throttled delete waits, and a late delete is not a fault (SeaWise B-332).**
R2 answered one key of a batch of 770 deletes, 16 at a time, with "Reduce your
concurrent request rate for the same object" twice (2026-10-30 03:37Z), and the
first failure stopped the stage red. The batch size was not the cause: since
the push, five more batches of 770 and every hourly batch of 1,562 went 16 at
a time without one (60 r2-full logs read 2026-11-02), and fewer workers would
add about 45 s to every forecast tick, which the next run waits for. So the
throttled key itself waits: it is tried again with backoff until the
deadline, and a key still not deleted is left for the next run with a
warning. The check's error stays for a file missing or wrong, and for an
extra key nobody meant to keep.

**Prefixes (SeaWise radar build 7, item 11).** The forecast's regional tier is
rendered by a workflow of its own and published under `forecast-regional/`:
`--prefix forecast-regional/` lists, puts, deletes and checks that part of the
bucket alone (its required pointer is its own `manifest.json`). The far tier
(SeaWise D-447, `forecast-far.yml`) is published the same way under
`forecast-far/`, its four layers (the close cells and national frame,
`regional/`, `wind/`, `cloud/`) each a directory with a pointer and a keep rule.
Neither main publish owns those folders (`layers.TIERS`), so neither touches or
warns of them. (Until B-413's fix the one main workflow published every folder
but these, passing `--ignore-prefix` for each; that option stays, unused by the
workflows.)

The main publishes still list the whole bucket and drop the keys they do not own
afterwards, the regional and far tiers' included: with the far tier about
seven more list requests each time a publish lists (twice), a second or two in
all, by the re-check reader's estimate. A folder-by-folder
listing that skipped them was built and set aside (SeaWise D-449 item 11):
R2 had never answered this repo's publishes a `Delimiter` listing, and one
that dropped entries while a carry was lost or a site regrew would have let
these guards put an older manifest back and delete pictures phones show.
"""
import argparse
import datetime
import hashlib
import json
import mimetypes
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import layers
from prune import named_by, to_remove

# Pointers are read every minute; frames are named by time or carry the run's version.
POINTER_CACHE = "public, max-age=60"
FRAME_CACHE = "public, max-age=600"

# Seconds from the start of a publish after which it stops before its next
# stage. Normal runs put a few hundred small files in seconds; the first run,
# into an empty bucket, may need two or three runs to fill it, which is fine.
DEADLINE_S = 120

# Without this the directory is no site at all: the measured job always writes it, and a measured job that
# cannot fails the run. Every other layer may be missing while a site regrows from an empty restore; R2 then holds
# it as it has it (guard, B-346). Until batch 13 the forecast's `manifest.json` was required too, and a guard
# refused a site under half the bucket's files (GUARD_FROM, 100 files and up): together they held all of R2 for
# about an hour after a cache loss, the newest measured frames included.
REQUIRED = ("observed/manifest.json",)

# The same for each owner's publish (`--layers`, SeaWise B-413): the measured site is no site without its measured
# manifest, as above; the forecast's is none without the radar forecast's own `manifest.json` (its render writes it
# last, and a render that fails stops the job before anything is published). Its cloud and wind may be missing while
# a forecast site regrows from an empty restore, and are then held as R2 has them (B-346).
REQUIRED_BY_OWNER = {
    "measured": ("observed/manifest.json",),
    "forecast": ("manifest.json",),
}

# The prune's keep rule for each directory, as the workflows run prune.py there:
# (--keep-newer-than, --from-replacement, --unstamped-as-old-as-stamped). One
# fact in two places, so test_workflow pins every prune line to this table.
KEEP_RULES = {
    "": (135, True, False),                   # the radar's forecast, in the site's root
    "observed/": (180, False, False),
    "nowcast/": (70, False, False),
    "cloud/": (135, True, True),
    "wind/": (135, True, True),
    "forecast-regional/": (135, True, False),  # its own workflow, under its own prefix
    # The far tier (SeaWise D-447): its own workflow, forecast-far.yml, under its own prefix. Its runner starts
    # with no carry, so these rules, judged here on R2's own listing, are what keep the set a phone may hold for
    # 135 minutes from its replacement; the workflow's prune lines find nothing to remove.
    "forecast-far/": (135, True, False),
    "forecast-far/regional/": (135, True, False),
    "forecast-far/wind/": (135, True, False),
    "forecast-far/cloud/": (135, True, False),
}

# Deletes go this many at a time, as puts do (see the note at the top), and a
# throttled one is tried this many times in all, waiting DELETE_BACKOFF_S,
# doubled each time up to DELETE_BACKOFF_CAP_S (B-332).
DELETE_WORKERS = 16
DELETE_TRIES = 6
DELETE_BACKOFF_S = 0.5
DELETE_BACKOFF_CAP_S = 8.0

# A pointer on R2 dated this far after the runner's clock is a fault, not a newer
# publish (guard): runners keep NTP time, and every pointer is stamped by one.
FUTURE_SLACK = datetime.timedelta(minutes=5)

# R2's answers that mean "slower", not "no".
THROTTLED = {"ServiceUnavailable", "SlowDown", "TooManyRequests", "RequestLimitExceeded",
             "Throttling", "ThrottlingException"}


def is_pointer(key):
    return key.rsplit("/", 1)[-1] == "manifest.json" or key == "lightning/index.json"


def directory_of(key):
    """The directory part of a key, ending in '/', or '' for the site's root."""
    return key.rsplit("/", 1)[0] + "/" if "/" in key else ""


def pointer_of(directory):
    """The key of a directory's pointer."""
    return "lightning/index.json" if directory == "lightning/" else directory + "manifest.json"


def generated_at(body):
    """A pointer's own `generatedAt` as a UTC datetime, or None when it has none readable."""
    try:
        text = json.loads(body).get("generatedAt")
        when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=datetime.timezone.utc)


def names_in(body):
    """Every picture a manifest names (prune.named_by), or None when it cannot be read."""
    try:
        return named_by(json.loads(body))
    except (ValueError, TypeError, AttributeError, KeyError):
        return None


def is_throttled(err):
    """True for R2's "slow down" answers: a 429 or 503, or one of THROTTLED's codes."""
    response = getattr(err, "response", None) or {}
    code = (response.get("Error") or {}).get("Code")
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return code in THROTTLED or status in (429, 503)


def content_type(key):
    if key.endswith(".png"):
        return "image/png"
    if key.endswith(".json"):
        return "application/json"
    return mimetypes.guess_type(key)[0] or "application/octet-stream"


def md5_of(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def local_files(root):
    """Every file under root, as key -> MD5. Keys use '/' and never start with it."""
    out = {}
    for d, _, names in os.walk(root):
        for n in names:
            path = os.path.join(d, n)
            key = os.path.relpath(path, root).replace(os.sep, "/")
            out[key] = md5_of(path)
    return out


def remote_files(client, bucket, prefix="", ignore=()):
    """Every object in the bucket (under `prefix`, if given) as key -> ETag without its quotes,
    leaving out keys under any of `ignore`."""
    out = {}
    kwargs = {"Bucket": bucket}
    if prefix:
        kwargs["Prefix"] = prefix
    for page in client.get_paginator("list_objects_v2").paginate(**kwargs):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if any(key.startswith(p) for p in ignore):
                continue
            if prefix and not key.startswith(prefix):
                continue
            out[key] = obj["ETag"].strip('"')
    return out


def plan(local, remote):
    """(frames to put, pointers to put, keys to delete), each sorted."""
    changed = [k for k in local if remote.get(k) != local[k]]
    frames = sorted(k for k in changed if not is_pointer(k))
    pointers = sorted(k for k in changed if is_pointer(k))
    deletes = sorted(k for k in remote if k not in local)
    return frames, pointers, deletes


def check_site(local, required=REQUIRED):
    """Refuse a directory that is no site at all. Returns a reason, or None.

    Its size against the bucket is no longer judged (B-346): a site that lacks a layer has it held (`guard`),
    and a delete elsewhere takes only what the prune's keep rule would, judged on R2's own listing (B-331).
    """
    missing = [k for k in required if k not in local]
    if missing:
        return f"the site lacks {', '.join(missing)}"
    return None


def put(client, bucket, root, key, prefix=""):
    local = key[len(prefix):] if prefix and key.startswith(prefix) else key
    with open(os.path.join(root, local), "rb") as f:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=f.read(),
            ContentType=content_type(key),
            CacheControl=POINTER_CACHE if is_pointer(key) else FRAME_CACHE,
        )


def read_local(root, key, prefix=""):
    local = key[len(prefix):] if prefix and key.startswith(prefix) else key
    with open(os.path.join(root, local), "rb") as f:
        return f.read()


def delete_all(client, bucket, keys, workers, deadline, sleep=time.sleep):
    """Delete every key, `workers` at a time; returns the keys left for the next run, sorted.

    One DeleteObject per key, never DeleteObjects: R2 does not bill deletes,
    and DeleteObjects needs a body checksum whose kind R2 may not accept. A
    throttled delete (`is_throttled`) is tried again after a backoff, up to
    DELETE_TRIES in all; it, and any key the deadline comes before, is left
    for the next run, whose plan holds it again (B-332). Any other failure
    stops the rest and raises, as every stage did before.
    """
    if not keys:
        return []

    def one(key):
        for attempt in range(DELETE_TRIES):
            if time.monotonic() > deadline:
                return key
            try:
                client.delete_object(Bucket=bucket, Key=key)
                return None
            except Exception as err:
                if not is_throttled(err):
                    raise
                if attempt == DELETE_TRIES - 1:
                    return key
                wait = min(DELETE_BACKOFF_CAP_S, DELETE_BACKOFF_S * 2 ** attempt) * (1 + random.random() / 2)
                if time.monotonic() + wait > deadline:
                    return key
                sleep(wait)
        return key

    left = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(one, k): k for k in keys}
        try:
            for fut in as_completed(futures):
                err = fut.exception()
                if err is not None:
                    raise RuntimeError(f"deleting {futures[fut]} failed: {err}") from err
                if fut.result() is not None:
                    left.append(fut.result())
        except BaseException:
            for other in futures:
                other.cancel()
            raise
    return sorted(left)


def guard(client, bucket, root, local, remote, deletes, now, log, prefix=""):
    """B-331's two rules and B-346's: (directories left as R2 has them, keys the site lacks that stay, faults).

    A directory whose pointer R2 holds and the site lacks is held whole (B-346): nothing in it is put or
    deleted, so a site regrowing from an empty restore never takes R2's last forecast, cloud, wind or nowcast.

    Reads R2's copy of every pointer the site would replace. A directory whose
    pointer R2 holds newer than the site's is held: nothing in it is put or
    deleted. Elsewhere a delete stands only where the directory's keep rule,
    judged on the site's names and R2's together, would remove it, with what
    R2's manifest names kept for this publish beside what the site's names. A
    pointer whose time cannot be read on either side is published as before.

    A pointer R2 holds dated more than FUTURE_SLACK after `now` is no newer
    state but a fault (a clock, or a hand or a test writing to the bucket): held,
    it would keep that layer up until the clock caught it, lightning aged by
    that very time on a phone (the promise-check reader's S1). It is published
    over, and named in the third value returned, which turns the job red.
    """
    held, local_named, remote_named, faults = set(), {}, {}, []
    for key in sorted(k for k in remote if is_pointer(k) and k not in local):
        held.add(directory_of(key))
        log(f"::warning::R2: this site lacks {key}: that layer is left as R2 has it until a site holds its own "
            f"(SeaWise B-346)")
    for key in sorted(k for k in local if is_pointer(k)):
        directory = directory_of(key)
        mine = read_local(root, key, prefix)
        if key.endswith("manifest.json"):
            local_named[directory] = names_in(mine)
        if key not in remote or remote[key] == local[key]:
            continue
        theirs = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        if key.endswith("manifest.json"):
            remote_named[directory] = names_in(theirs) or set()
        r2_time, site_time = generated_at(theirs), generated_at(mine)
        if r2_time is None or site_time is None:
            log(f"::warning::R2: {key}: no generatedAt to compare on one side; published as before")
        elif r2_time > now + FUTURE_SLACK:
            faults.append(key)
            log(f"::error::R2: {key} on R2 is dated {r2_time:%Y-%m-%d %H:%M:%SZ}, after this runner's clock "
                f"({now:%H:%M:%SZ}): not a newer publish; published over it (SeaWise B-331)")
        elif r2_time > site_time:
            held.add(directory)
            log(f"::warning::R2: {key} on R2 is newer than this site's ({r2_time:%H:%M:%SZ} against "
                f"{site_time:%H:%M:%SZ}): that layer is left as R2 has it. This run's cache is older than "
                f"the last publish, so a carry was lost (SeaWise B-331)")

    kept = set()
    by_directory = {}
    for key in deletes:
        by_directory.setdefault(directory_of(key), []).append(key)
    for directory, keys in by_directory.items():
        if directory in held:
            kept.update(keys)
            continue
        rule = KEEP_RULES.get(directory)
        if rule is None or pointer_of(directory) not in local or local_named.get(directory) is None:
            continue
        grace, from_replacement, unstamped_as_old = rule
        n = len(directory)
        names = sorted({k[n:] for k in list(local) + list(remote) if directory_of(k) == directory})
        keep = local_named[directory] | remote_named.get(directory, set()) | {"manifest.json"}
        removable = set(to_remove(names, keep, now, grace, from_replacement=from_replacement,
                                  unstamped_as_old_as_stamped=unstamped_as_old))
        kept.update(k for k in keys if k[n:] not in removable)
    return held, kept, faults


def run_all(action, client, bucket, root, keys, workers, deadline, what, prefix=""):
    """Do action for every key; the first failure, or the deadline, stops the rest and raises."""
    if not keys:
        return
    if time.monotonic() > deadline:
        raise TimeoutError(f"past the publish's deadline before {what}; the next run carries on")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(action, client, bucket, root, k, prefix): k for k in keys}
        try:
            for fut in as_completed(futures):
                err = fut.exception()
                if err is not None:
                    raise RuntimeError(f"{what} {futures[fut]} failed: {err}") from err
                if time.monotonic() > deadline:
                    raise TimeoutError(f"past the publish's deadline while {what}; the next run carries on")
        except BaseException:
            for other in futures:
                other.cancel()
            raise


def mine(keys, owner):
    """The keys `owner`'s publish may touch (`layers.owns`), as a dict when given one; all of them with no owner."""
    if owner is None:
        return keys
    if isinstance(keys, dict):
        return {k: v for k, v in keys.items() if layers.owns(owner, k)}
    return [k for k in keys if layers.owns(owner, k)]


def publish(client, bucket, root, workers=16, log=print, deadline_s=DEADLINE_S, prefix="", ignore=(),
            now=None, sleep=time.sleep, delete_workers=DELETE_WORKERS, owner=None):
    """Publish root to the bucket in the safe order, then check it. Returns 0 or 1.

    With `prefix`, root is published under it and only that part of the bucket
    is read, deleted or checked; with `ignore`, keys under those prefixes are
    left alone (another workflow's). With `owner` ("measured" or "forecast",
    SeaWise B-413), only the keys `layers.py` gives that owner are published,
    listed, deleted or checked: a file of another owner's in root is left out,
    and said. `now` is the keep rule's clock (UTC).
    """
    if owner is not None and (prefix or owner not in layers.OWNERS):
        raise ValueError(f"no such owner's publish: {owner!r}{' under a prefix' if prefix else ''}")
    deadline = time.monotonic() + deadline_s
    local = {prefix + k: v for k, v in local_files(root).items()}
    foreign = sorted(set(local) - set(mine(local, owner)))
    if foreign:
        log(f"::warning::R2: this site holds {len(foreign)} files of layers the {owner} publish does not own "
            f"(first {foreign[:3]}); left out, never published from here (SeaWise B-413)")
    local = mine(local, owner)
    remote = mine(remote_files(client, bucket, prefix, ignore), owner)
    if prefix:
        required = (prefix + "manifest.json",)
    elif owner is not None:
        required = REQUIRED_BY_OWNER[owner]
    else:
        required = REQUIRED
    reason = check_site(local, required)
    if reason:
        log(f"::error::R2: refusing to publish {root}: {reason}; nothing changed")
        return 1
    frames, pointers, deletes = plan(local, remote)
    held, kept, faults = guard(client, bucket, root, local, remote, deletes,
                               now or datetime.datetime.now(datetime.timezone.utc), log, prefix)
    frames = [k for k in frames if directory_of(k) not in held]
    pointers = [k for k in pointers if directory_of(k) not in held]
    deletes = [k for k in deletes if k not in kept]
    where = f" under {prefix}" if prefix else (f", the {owner} layers" if owner else "")
    log(f"R2{where}: {len(local)} files here, {len(remote)} in the bucket; "
        f"{len(frames)} frames and {len(pointers)} pointers to put, {len(deletes)} to delete"
        + (f" ({len(kept)} the site lacks kept on R2)" if kept else ""))
    run_all(put, client, bucket, root, frames, workers, deadline, "putting frames", prefix)
    run_all(put, client, bucket, root, pointers, workers, deadline, "putting pointers", prefix)
    late = delete_all(client, bucket, deletes, delete_workers, deadline, sleep)
    if late:
        log(f"::warning::R2: {len(late)} of {len(deletes)} deletes left for the next run, R2 throttling them or "
            f"the deadline reached (first {late[:3]}); every file this run publishes had landed (SeaWise B-332)")

    after = mine(remote_files(client, bucket, prefix, ignore), owner)
    wrong = sorted(k for k in local if directory_of(k) not in held and after.get(k) != local[k])
    meant = kept | set(late)
    extra = sorted(k for k in after if k not in local and k not in meant)
    if wrong or extra:
        log(f"::error::R2 check: {len(wrong)} files differ or are missing "
            f"(first {wrong[:3]}), {len(extra)} extra (first {extra[:3]})")
        return 1
    published = sum(1 for k in local if directory_of(k) not in held)
    if held or kept or late:
        log(f"R2 check: the bucket holds this run's {published} files, with {len(held)} layers left as R2 has "
            f"them, {len(kept)} files the site lacks kept and {len(late)} deletes left for the next run")
    else:
        log(f"R2 check: the bucket holds this run's {len(local)} files exactly")
    return 1 if faults else 0


SECRETS = ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")


def settings_from_env(environ):
    """The three secrets, with any spaces or line breaks around them removed.

    A value pasted into GitHub's secret box keeps the line break of an Enter
    pressed after it; in a key that breaks every request's signature header
    (the first run with secrets, 2026-10-04: "Invalid header value"). Unset or
    blank ones come back as "".
    """
    return {n: (environ.get(n) or "").strip() for n in SECRETS}


def client_from_env(settings):
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=settings["R2_ENDPOINT"],
        aws_access_key_id=settings["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=settings["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
        config=Config(
            # Some SDK versions send checksum headers R2 rejects; this script
            # compares MD5 ETags, so it asks for checksums only where required.
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            # Short and few, so a stalled R2 costs seconds, not minutes (see above):
            # two tries in all, the first and one retry.
            retries={"total_max_attempts": 2, "mode": "standard"},
            connect_timeout=5,
            read_timeout=10,
            max_pool_connections=32,
        ),
    )


def arguments(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--bucket", default=os.environ.get("R2_BUCKET", "seawise-radar"))
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--deadline", type=float, default=DEADLINE_S, metavar="SECONDS",
                    help=f"stop before the next stage past this many seconds (default {DEADLINE_S}, the main "
                         "workflows'; the far tier, which nothing waits on, passes 600)")
    ap.add_argument("--prefix", default="", help="publish under this key prefix and touch only it (ends in /)")
    ap.add_argument("--ignore-prefix", action="append", default=[], metavar="PREFIX",
                    help="leave keys under this prefix alone (another workflow's); may repeat")
    ap.add_argument("--layers", choices=sorted(layers.OWNERS), default=None,
                    help="publish only the keys this workflow owns (layers.py): radar.yml's 'measured', "
                         "forecast.yml's 'forecast' (SeaWise B-413)")
    args = ap.parse_args(argv)
    if args.prefix and not args.prefix.endswith("/"):
        args.prefix += "/"
    if args.layers and args.prefix:
        ap.error("--layers is a main workflow's publish, in the site's root; --prefix is a tier's")
    return args


def main(argv=None):
    args = arguments(argv)
    settings = settings_from_env(os.environ)
    absent = [n for n in SECRETS if not settings[n]]
    if absent:
        print(f"::warning::R2 not configured ({', '.join(absent)} unset); nothing published to R2")
        return 0
    try:
        return publish(client_from_env(settings), args.bucket, args.dir, args.workers, deadline_s=args.deadline,
                       prefix=args.prefix, ignore=tuple(args.ignore_prefix), owner=args.layers)
    except Exception as err:  # one line in the run's summary, then a failed step
        print(f"::error::R2 publish stopped: {err}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
