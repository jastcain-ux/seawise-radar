"""The R2 publisher's order and safety, against an in-memory bucket (no network, no boto3)."""
import contextlib
import datetime
import hashlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import publish_r2 as p


class Throttled(Exception):
    """What botocore raises for R2's "slow down", as far as publish_r2 reads it."""

    def __init__(self, code="ServiceUnavailable", status=503):
        super().__init__(f"An error occurred ({code}) when calling the DeleteObject operation: "
                         "Reduce your concurrent request rate for the same object.")
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


class FakeBucket:
    """Enough of boto3's S3 client for publish(): list, get, put, delete, in call order."""

    def __init__(self, objects=None, fail_on=None, put_delay=0, throttle=None, delete_delay=0, fail_get=False):
        self.objects = dict(objects or {})  # key -> bytes
        self.calls = []                     # ("put" | "delete", key), in order
        self.gets = []                      # keys read with get_object
        self.fail_on = fail_on              # a key whose put raises
        self.put_delay = put_delay          # seconds each put takes
        self.throttle = throttle            # (key, deletes in flight, tries so far) -> an exception to raise, or None
        self.delete_delay = delete_delay    # seconds each delete takes
        self.fail_get = fail_get            # every get_object raises
        self.lock = threading.Lock()
        self.in_flight = 0
        self.most_in_flight = 0
        self.delete_tries = {}
        self.listings = []                  # (Prefix, Delimiter) of every listing asked
        self.listed = []                    # every key a listing returned

    def get_object(self, Bucket, Key):
        if self.fail_get:
            raise IOError("read failed")
        self.gets.append(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        bucket = self

        class Pager:
            def paginate(self, Bucket, Prefix="", Delimiter=None):
                """S3's ListObjectsV2 rules, as boto3 hands the pages back: entries in key order, a key with the
                delimiter past the prefix rolled up into its folder (counted once, where its first key falls), and
                an empty "Contents" or "CommonPrefixes" left out of the page altogether (the re-check reader's S-1:
                a fake that always sent both let `page["Contents"]` pass, which would crash on R2)."""
                bucket.listings.append((Prefix, Delimiter))
                items = []
                for k in sorted((k for k in bucket.objects if k.startswith(Prefix)), key=lambda k: k.encode()):
                    rest = k[len(Prefix):]
                    if Delimiter and Delimiter in rest:
                        folder = Prefix + rest[:rest.index(Delimiter) + len(Delimiter)]
                        if not items or items[-1] != ("folder", folder):
                            items.append(("folder", folder))
                    else:
                        items.append(("key", k))
                        bucket.listed.append(k)
                for i in range(0, max(len(items), 1), 2):  # small pages, so paging is exercised
                    page, chunk = {}, items[i:i + 2]
                    contents = [{"Key": k, "ETag": '"%s"' % hashlib.md5(bucket.objects[k]).hexdigest()}
                                for kind, k in chunk if kind == "key"]
                    folders = [{"Prefix": f} for kind, f in chunk if kind == "folder"]
                    if contents:
                        page["Contents"] = contents
                    if folders:
                        page["CommonPrefixes"] = folders
                    yield page
        return Pager()

    def put_object(self, Bucket, Key, Body, ContentType, CacheControl):
        time.sleep(self.put_delay)
        if Key == self.fail_on:
            raise IOError("boom")
        self.calls.append(("put", Key, ContentType, CacheControl))
        self.objects[Key] = Body

    def delete_object(self, Bucket, Key):
        with self.lock:
            self.in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
            tries = self.delete_tries.get(Key, 0)
            self.delete_tries[Key] = tries + 1
            err = self.throttle(Key, self.in_flight, tries) if self.throttle else None
        try:
            time.sleep(self.delete_delay)
            if err is not None:
                raise err
            with self.lock:
                self.calls.append(("delete", Key))
                self.objects.pop(Key, None)
        finally:
            with self.lock:
                self.in_flight -= 1


def site(files):
    root = tempfile.mkdtemp()
    for key, body in files.items():
        path = os.path.join(root, *key.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(body)
    return root


BASE = {
    "manifest.json": b'{"frames":["a-refc-0015.png"]}',
    "a-refc-0015.png": b"forecast",
    "observed/manifest.json": b'{"frames":["n-1250.png"]}',
    "observed/n-1250.png": b"measured",
    "lightning/index.json": b'{"cells":[]}',
    "lightning/a.json": b"[]",
}


def quiet(*_):
    pass


class PublishOrder(unittest.TestCase):
    def test_every_frame_lands_before_any_pointer_and_deletes_come_last(self):
        bucket = FakeBucket({"observed/n-1240.png": b"old"})
        self.assertEqual(p.publish(bucket, "b", site(BASE), workers=4, log=quiet), 0)
        kinds = [(c[0], p.is_pointer(c[1])) for c in bucket.calls]
        first_pointer = kinds.index(("put", True))
        self.assertTrue(all(k == ("put", False) for k in kinds[:first_pointer]))
        self.assertTrue(all(k == ("put", True) for k in kinds[first_pointer:-1]))
        self.assertEqual(bucket.calls[-1], ("delete", "observed/n-1240.png"))
        self.assertEqual(set(bucket.objects), set(BASE))

    def test_a_failed_frame_stops_pointers_and_deletes(self):
        bucket = FakeBucket({"observed/n-1240.png": b"old"}, fail_on="observed/n-1250.png")
        with self.assertRaises(RuntimeError):
            p.publish(bucket, "b", site(BASE), workers=1, log=quiet)
        self.assertFalse(any(p.is_pointer(c[1]) for c in bucket.calls))
        self.assertFalse(any(c[0] == "delete" for c in bucket.calls))
        self.assertIn("observed/n-1240.png", bucket.objects)

    def test_only_changed_files_are_put(self):
        bucket = FakeBucket(BASE)
        files = dict(BASE, **{"observed/n-1300.png": b"new", "observed/manifest.json": b'{"frames":["n-1300.png"]}'})
        self.assertEqual(p.publish(bucket, "b", site(files), log=quiet), 0)
        self.assertEqual(sorted(c[1] for c in bucket.calls), ["observed/manifest.json", "observed/n-1300.png"])

    def test_same_size_new_content_is_put(self):
        bucket = FakeBucket(BASE)
        files = dict(BASE, **{"a-refc-0015.png": b"FORECAST"})  # same length, new bytes
        self.assertEqual(p.publish(bucket, "b", site(files), log=quiet), 0)
        self.assertEqual([c[1] for c in bucket.calls], ["a-refc-0015.png"])

    def test_headers(self):
        bucket = FakeBucket()
        p.publish(bucket, "b", site(BASE), log=quiet)
        got = {c[1]: (c[2], c[3]) for c in bucket.calls}
        self.assertEqual(got["manifest.json"], ("application/json", "public, max-age=60"))
        self.assertEqual(got["lightning/index.json"], ("application/json", "public, max-age=60"))
        self.assertEqual(got["lightning/a.json"], ("application/json", "public, max-age=600"))
        self.assertEqual(got["observed/n-1250.png"], ("image/png", "public, max-age=600"))


class PublishSafety(unittest.TestCase):
    def test_a_site_without_its_manifests_publishes_nothing(self):
        bucket = FakeBucket(BASE)
        files = {k: v for k, v in BASE.items() if k != "observed/manifest.json"}
        self.assertEqual(p.publish(bucket, "b", site(files), log=quiet), 1)
        self.assertEqual(bucket.calls, [])

    def test_a_site_far_smaller_than_the_bucket_still_publishes_and_takes_nothing_the_keep_rule_keeps(self):
        # Until batch 13 a site under half the bucket was refused whole (B-346). The keep rule makes it safe: the
        # bucket's measured frames younger than 180 minutes stay, though the site lacks them.
        young = {f"observed/n-20261102T{h:02d}{m:02d}Z-r1.png": b"x" for h in (16, 17) for m in range(0, 60, 1)}
        old = {f"observed/n-20261102T{h:02d}{m:02d}Z-r1.png": b"x" for h in (13, 14) for m in range(0, 60, 10)}
        mine = dict(BASE, **{"observed/manifest.json": json.dumps({
            "generatedAt": "2026-11-02T17:55:00Z", "frames": [{"image": "n-20261102T1750Z-r1.png"}]}).encode(),
            "observed/n-20261102T1750Z-r1.png": b"new"})
        bucket = FakeBucket(dict(BASE, **young, **old))
        self.assertGreater(len(bucket.objects), 2 * len(mine))
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0)
        self.assertTrue(set(young) <= set(bucket.objects), "younger than 180 minutes: kept for a phone")
        self.assertFalse(set(old) & set(bucket.objects), "past 180 minutes: gone, as the prune would")

    def test_a_layer_missing_from_the_site_is_held_as_r2_has_it(self):
        # B-346, replacing "dropped as Pages drops it": no step deletes a layer's folder, so a missing one means a
        # site regrowing from an empty restore, and Pages keeps its last whole site too (site_check.py).
        wind = {f"wind/c-wind-{i:04d}.png": b"w" for i in range(150)}
        bucket = FakeBucket(dict(BASE, **wind, **{"wind/manifest.json": b'{"generatedAt": "2026-11-02T20:00:00Z"}'}))
        files = dict(BASE, **{f"observed/n-{i:04d}.png": b"m" for i in range(150)})
        logged = []
        self.assertEqual(p.publish(bucket, "b", site(files), log=logged.append), 0)
        self.assertTrue(set(wind) | {"wind/manifest.json"} <= set(bucket.objects))
        self.assertFalse(any(c[1].startswith("wind/") for c in bucket.calls))
        self.assertTrue(any("::warning::" in m and "wind/manifest.json" in m and "B-346" in m for m in logged))
        self.assertTrue(set(files) <= set(bucket.objects))

    def test_a_folder_r2_holds_with_no_pointer_anywhere_still_goes(self):
        # Only a layer, a folder R2 holds a pointer for, is held: stray files elsewhere still go as before.
        bucket = FakeBucket(dict(BASE, **{"old/x.png": b"x", "old/y.png": b"y"}))
        self.assertEqual(p.publish(bucket, "b", site(BASE), log=quiet), 0)
        self.assertEqual(set(bucket.objects), set(BASE))

    def test_after_a_gap_every_measured_name_changes_and_it_still_publishes(self):
        old = {f"observed/n-0{i:03d}.png": b"old%d" % i for i in range(200)}
        new = {f"observed/n-1{i:03d}.png": b"new%d" % i for i in range(200)}
        bucket = FakeBucket(dict(BASE, **old))
        self.assertEqual(p.publish(bucket, "b", site(dict(BASE, **new)), log=quiet), 0)
        self.assertEqual(sum(1 for c in bucket.calls if c[0] == "delete"), 200)
        self.assertEqual(set(bucket.objects), set(BASE) | set(new))

    def test_past_the_deadline_no_pointer_or_delete_is_sent(self):
        frames = {f"observed/n-{i:04d}.png": b"f%d" % i for i in range(40)}
        bucket = FakeBucket({"observed/old.png": b"o"}, put_delay=0.02)
        with self.assertRaises(TimeoutError):
            p.publish(bucket, "b", site(dict(BASE, **frames)), workers=1, log=quiet, deadline_s=0.1)
        self.assertFalse(any(p.is_pointer(c[1]) for c in bucket.calls))
        self.assertFalse(any(c[0] == "delete" for c in bucket.calls))
        self.assertLess(len(bucket.calls), 40)

    def test_a_nearly_empty_bucket_is_not_guarded(self):
        bucket = FakeBucket({"r2-check.txt": b"t", "r2-check.png": b"p"})
        self.assertEqual(p.publish(bucket, "b", site(BASE), log=quiet), 0)
        self.assertEqual(set(bucket.objects), set(BASE))

    def test_the_check_fails_when_the_bucket_does_not_match(self):
        class Forgetful(FakeBucket):
            def put_object(self, **kw):
                super().put_object(**kw)
                if kw["Key"] == "lightning/a.json":
                    self.objects[kw["Key"]] = b"something else"
        self.assertEqual(p.publish(Forgetful(), "b", site(BASE), log=quiet), 1)

    def test_without_secrets_it_does_nothing_and_succeeds(self):
        saved = {n: os.environ.pop(n, None) for n in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")}
        try:
            import sys
            argv, sys.argv = sys.argv, ["publish_r2.py", "--dir", site(BASE)]
            out = io.StringIO()  # held back, or the workflow reads the warning as its own
            try:
                with contextlib.redirect_stdout(out):
                    self.assertEqual(p.main(), 0)
            finally:
                sys.argv = argv
            self.assertIn("R2 not configured", out.getvalue())
        finally:
            for n, v in saved.items():
                if v is not None:
                    os.environ[n] = v


class DeadlineOptionTests(unittest.TestCase):
    """The far publish's own deadline (the far tier's reader, S3); the main publishes keep DEADLINE_S."""

    def test_the_default_is_the_main_workflows_and_the_far_tier_may_ask_longer(self):
        self.assertEqual(p.arguments(["--dir", "x"]).deadline, p.DEADLINE_S)
        self.assertEqual(p.DEADLINE_S, 120)
        self.assertEqual(p.arguments(["--dir", "x", "--deadline", "600"]).deadline, 600.0)

    def test_main_hands_the_deadline_to_the_publish(self):
        seen = {}

        def publish(client, bucket, root, workers=16, **kw):
            seen.update(kw)
            return 0
        env = {"R2_ENDPOINT": "https://example.invalid", "R2_ACCESS_KEY_ID": "test", "R2_SECRET_ACCESS_KEY": "test"}
        with mock.patch.dict(os.environ, env), mock.patch.object(p, "publish", publish), \
                mock.patch.object(p, "client_from_env", lambda settings: FakeBucket()):
            self.assertEqual(p.main(["--dir", site(BASE), "--prefix", "forecast-far", "--deadline", "600"]), 0)
            self.assertEqual((seen["deadline_s"], seen["prefix"]), (600.0, "forecast-far/"))
            self.assertEqual(p.main(["--dir", site(BASE)]), 0)
            self.assertEqual(seen["deadline_s"], 120)


class Secrets(unittest.TestCase):
    def test_line_breaks_and_spaces_pasted_with_a_secret_are_removed(self):
        got = p.settings_from_env({
            "R2_ENDPOINT": " https://acct.r2.cloudflarestorage.com\n",
            "R2_ACCESS_KEY_ID": "abc123\n",
            "R2_SECRET_ACCESS_KEY": "\tsecret \r\n",
        })
        self.assertEqual(got, {
            "R2_ENDPOINT": "https://acct.r2.cloudflarestorage.com",
            "R2_ACCESS_KEY_ID": "abc123",
            "R2_SECRET_ACCESS_KEY": "secret",
        })

    def test_a_blank_secret_counts_as_unset(self):
        got = p.settings_from_env({"R2_ENDPOINT": "\n", "R2_ACCESS_KEY_ID": "x"})
        self.assertEqual(got["R2_ENDPOINT"], "")
        self.assertEqual(got["R2_SECRET_ACCESS_KEY"], "")


class PrefixTests(unittest.TestCase):
    """The forecast's regional tier under its own prefix (radar build 7, item 11)."""

    REGIONAL = {"forecast-regional/manifest.json": b'{"frames":["forecast-regional/r-refc-0015-x.png"]}',
                "forecast-regional/r-refc-0015-x.png": b"regional"}

    def test_a_prefixed_publish_touches_only_its_part_of_the_bucket(self):
        bucket = FakeBucket({**BASE, "forecast-regional/old-refc-0015-w.png": b"stale"})
        root = site({"manifest.json": self.REGIONAL["forecast-regional/manifest.json"],
                     "r-refc-0015-x.png": b"regional"})
        self.assertEqual(p.publish(bucket, "b", root, log=lambda *_: None, prefix="forecast-regional/"), 0)
        self.assertEqual([c[1] for c in bucket.calls if c[0] == "put"],
                         ["forecast-regional/r-refc-0015-x.png", "forecast-regional/manifest.json"])
        self.assertEqual([c[1] for c in bucket.calls if c[0] == "delete"], ["forecast-regional/old-refc-0015-w.png"])
        for key in BASE:
            self.assertIn(key, bucket.objects, "the main site is untouched")

    def test_the_main_publish_leaves_the_ignored_prefix_alone(self):
        bucket = FakeBucket({**BASE, **self.REGIONAL})
        root = site(BASE)
        self.assertEqual(p.publish(bucket, "b", root, log=lambda *_: None, ignore=("forecast-regional/",)), 0)
        self.assertEqual([c for c in bucket.calls if c[0] == "delete"], [])
        for key in self.REGIONAL:
            self.assertIn(key, bucket.objects)

    def test_without_the_ignore_the_main_publish_would_hold_the_tier_and_warn_every_run(self):
        # The reason the ignore exists: pinned so a dropped flag shows up as a failed test. Until batch 13 the main
        # publish deleted the tier (a 404 on a phone); since B-346 a layer the site lacks is held, so the tier stays,
        # but every main publish would warn of it as a site regrowing from nothing.
        bucket = FakeBucket({**BASE, **self.REGIONAL})
        logged = []
        p.publish(bucket, "b", site(BASE), log=logged.append)
        self.assertEqual([c for c in bucket.calls if c[0] == "delete"], [])
        self.assertTrue(any("forecast-regional/manifest.json" in m and "B-346" in m for m in logged))

    def test_a_prefixed_site_needs_only_its_own_manifest(self):
        bucket = FakeBucket(BASE)
        self.assertEqual(p.publish(bucket, "b", site({"r-refc-0015-x.png": b"x"}), log=lambda *_: None,
                                   prefix="forecast-regional/"), 1, "no manifest: refused")
        self.assertEqual(p.publish(bucket, "b", site({"manifest.json": b"{}", "r-refc-0015-x.png": b"x"}),
                                   log=lambda *_: None, prefix="forecast-regional/"), 0)


def manifest(generated, images, **extra):
    return json.dumps(dict(generatedAt=generated, frames=[{"image": i} for i in images], **extra)).encode()


def forecast(stamp, cells=("a", "b")):
    """A forecast set's frames, named as render.py names them, by publication stamp."""
    return {f"{c}-refc-0015-{stamp}.png": f"{c}{stamp}".encode() for c in cells}


NOW = datetime.datetime(2026, 11, 2, 18, 0, tzinfo=datetime.timezone.utc)


def a_site(root_stamp, generated, older_sets=(), observed_generated="2026-11-02T17:55:00Z"):
    """A whole site: the forecast set stamped root_stamp in the root, any older sets beside it, a measured half."""
    files = {"manifest.json": manifest(generated, forecast(root_stamp)),
             "observed/manifest.json": manifest(observed_generated, ["n-20261102T1750Z-abc.png"]),
             "observed/n-20261102T1750Z-abc.png": b"measured",
             "lightning/index.json": json.dumps({"generatedAt": observed_generated, "cells": []}).encode(),
             "lightning/a.json": b"[]"}
    for stamp in (root_stamp,) + tuple(older_sets):
        files.update(forecast(stamp))
    return files


class NeverBackInTime(unittest.TestCase):
    """B-331: a site restored from an older carry never takes R2's newer state away."""

    def test_an_older_carry_leaves_the_newer_forecast_and_the_frames_it_names(self):
        # R2 has the 17:14 set the lost carry made; this site was restored from the carry before it (16:14).
        r2 = a_site("20261102T1714Z", "2026-11-02T17:14:05Z", older_sets=("20261102T1614Z",),
                    observed_generated="2026-11-02T17:45:00Z")
        bucket = FakeBucket(r2)
        lines = []
        mine = a_site("20261102T1614Z", "2026-11-02T16:14:05Z")
        self.assertEqual(p.publish(bucket, "b", site(mine), log=lines.append, now=NOW), 0)
        self.assertEqual(bucket.objects["manifest.json"], r2["manifest.json"], "the forecast pointer never goes back")
        for key in forecast("20261102T1714Z"):
            self.assertIn(key, bucket.objects, "every frame R2's manifest names stays")
        self.assertEqual(bucket.objects["observed/manifest.json"], mine["observed/manifest.json"],
                         "a newer measured half still goes out")
        self.assertTrue(any("manifest.json on R2 is newer" in l and "B-331" in l for l in lines), lines)
        self.assertTrue(lines[-1].startswith("R2 check: the bucket holds"), lines[-1])

    def test_a_held_layer_gets_no_put_and_no_delete(self):
        r2 = a_site("20261102T1714Z", "2026-11-02T17:14:05Z", older_sets=("20261102T1614Z", "20261102T1514Z"))
        bucket = FakeBucket(r2)
        mine = a_site("20261102T1614Z", "2026-11-02T16:14:05Z", older_sets=("20261102T1314Z",))
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0)
        root = [c for c in bucket.calls if "/" not in c[1]]
        self.assertEqual(root, [], "the root is left exactly as R2 has it")
        self.assertNotIn("a-refc-0015-20261102T1314Z.png", bucket.objects, "nothing older is put back")

    def test_a_newer_render_after_it_keeps_the_set_the_site_never_had_for_135_minutes(self):
        # The run after: its forecast job drew 18:00's set; its site still lacks the 17:14 set its carry lost.
        r2 = a_site("20261102T1714Z", "2026-11-02T17:14:05Z", older_sets=("20261102T1614Z",))
        bucket = FakeBucket(r2)
        mine = a_site("20261102T1800Z", "2026-11-02T18:00:30Z", older_sets=("20261102T1614Z",))
        lines = []
        self.assertEqual(p.publish(bucket, "b", site(mine), log=lines.append,
                                   now=NOW + datetime.timedelta(minutes=5)), 0)
        self.assertEqual(bucket.objects["manifest.json"], mine["manifest.json"])
        for key in forecast("20261102T1714Z"):
            self.assertIn(key, bucket.objects, "replaced 5 minutes ago: a phone may still be loading it")
        self.assertTrue(any("2 the site lacks kept on R2" in l for l in lines), lines)
        # 20 minutes on, R2's manifest no longer names it: the keep rule alone keeps it (the build reader's S1).
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet,
                                   now=NOW + datetime.timedelta(minutes=20)), 0)
        for key in forecast("20261102T1714Z"):
            self.assertIn(key, bucket.objects, "replaced 20 minutes ago")
        # 135 minutes after its replacement it goes, as the prune would have removed it.
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet,
                                   now=NOW + datetime.timedelta(minutes=136)), 0)
        for key in forecast("20261102T1714Z"):
            self.assertNotIn(key, bucket.objects)

    def test_a_key_nobody_planned_inside_a_held_layer_is_still_an_error(self):
        class Haunted(FakeBucket):
            def get_object(self, Bucket, Key):  # after the plan's listing: a key the plan never saw
                self.objects["b-refc-0015-20261102T1715Z.png"] = b"?"
                return super().get_object(Bucket, Key)
        r2 = a_site("20261102T1714Z", "2026-11-02T17:14:05Z")
        lines = []
        self.assertEqual(p.publish(Haunted(r2), "b", site(a_site("20261102T1614Z", "2026-11-02T16:14:05Z")),
                                   log=lines.append, now=NOW), 1)
        self.assertTrue(any("1 extra" in l for l in lines), lines)

    def test_a_pointer_dated_after_the_clock_is_published_over_and_turns_the_job_red(self):
        # The promise-check reader's S1: held, a future-dated index would freeze lightning a phone reads as fresh.
        future = json.dumps({"generatedAt": "2026-11-03T06:00:00Z", "cells": [9]}).encode()
        bucket = FakeBucket(dict(BASE, **{"lightning/index.json": future}))
        mine = dict(BASE, **{"lightning/index.json": json.dumps({"generatedAt": "2026-11-02T17:55:00Z", "cells": []}).encode()})
        lines = []
        self.assertEqual(p.publish(bucket, "b", site(mine), log=lines.append, now=NOW), 1)
        self.assertEqual(bucket.objects["lightning/index.json"], mine["lightning/index.json"])
        self.assertTrue(any(l.startswith("::error::R2: lightning/index.json on R2 is dated") for l in lines), lines)
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0, "mended: the next run is green")
        # Within FUTURE_SLACK it is a newer publish, held as any.
        near = json.dumps({"generatedAt": "2026-11-02T18:04:00Z", "cells": [9]}).encode()
        bucket = FakeBucket(dict(BASE, **{"lightning/index.json": near}))
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0)
        self.assertEqual(bucket.objects["lightning/index.json"], near)

    def test_after_a_forecast_gap_the_set_r2_alone_has_is_timed_from_its_replacement(self):
        # Three hours between publishes (NOMADS down): timed from its own stamp the 14:00 set would go at once.
        r2 = a_site("20261102T1400Z", "2026-11-02T14:00:30Z")
        bucket = FakeBucket(r2)
        mine = a_site("20261102T1700Z", "2026-11-02T17:00:30Z")
        later = datetime.datetime(2026, 11, 2, 17, 20, tzinfo=datetime.timezone.utc)
        for now in (later - datetime.timedelta(minutes=15), later):
            self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=now), 0)
        for key in forecast("20261102T1400Z"):
            self.assertIn(key, bucket.objects, "replaced 20 minutes ago, though stamped 200 minutes ago")

    def test_the_changeovers_unstamped_names_stay_while_the_first_stamped_set_is_young(self):
        # B-282's changeover on R2 alone: the site lacks the old names; they stay until the stamped set is 135 minutes old.
        unstamped = {f"cloud/c-cloud-{m:04d}.png": b"u" for m in range(0, 120, 60)}
        stamped = {"cloud/c-cloud-0060-20261102T1730Z.png": b"c"}
        cloud_manifest = manifest("2026-11-02T17:30:30Z", ["c-cloud-0060-20261102T1730Z.png"])
        bucket = FakeBucket(dict(BASE, **unstamped, **stamped, **{"cloud/manifest.json": cloud_manifest}))
        mine = dict(BASE, **stamped, **{"cloud/manifest.json": cloud_manifest})
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0)
        for key in unstamped:
            self.assertIn(key, bucket.objects, "the stamped set is 30 minutes old")

    def test_the_lightning_index_never_goes_back(self):
        r2 = dict(BASE, **{"lightning/index.json": json.dumps({"generatedAt": "2026-11-02T17:55:00Z", "cells": [1]}).encode(),
                           "lightning/b.json": b"[1]"})
        bucket = FakeBucket(r2)
        mine = dict(BASE, **{"lightning/index.json": json.dumps({"generatedAt": "2026-11-02T17:35:00Z", "cells": []}).encode()})
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0)
        self.assertEqual(bucket.objects["lightning/index.json"], r2["lightning/index.json"])
        self.assertIn("lightning/b.json", bucket.objects, "a held layer deletes nothing")

    def test_the_regional_tier_under_its_prefix_never_goes_back_either(self):
        newer = {"forecast-regional/manifest.json": manifest("2026-11-02T17:18:51Z", ["r-refc-0015-20261102T1718Z.png"]),
                 "forecast-regional/r-refc-0015-20261102T1718Z.png": b"new"}
        bucket = FakeBucket(dict(BASE, **newer))
        older = {"manifest.json": manifest("2026-11-02T16:18:51Z", ["r-refc-0015-20261102T1618Z.png"]),
                 "r-refc-0015-20261102T1618Z.png": b"old"}
        self.assertEqual(p.publish(bucket, "b", site(older), log=quiet, prefix="forecast-regional/", now=NOW), 0)
        for key, body in newer.items():
            self.assertEqual(bucket.objects[key], body)

    def test_a_pointer_with_no_time_is_published_as_before(self):
        bucket = FakeBucket(dict(BASE, **{"manifest.json": b'{"frames":[]}'}))
        lines = []
        self.assertEqual(p.publish(bucket, "b", site(BASE), log=lines.append, now=NOW), 0)
        self.assertEqual(bucket.objects["manifest.json"], BASE["manifest.json"])
        self.assertTrue(any("no generatedAt" in l for l in lines))

    def test_r2s_pointer_unreadable_stops_before_anything_changes(self):
        bucket = FakeBucket(a_site("20261102T1714Z", "2026-11-02T17:14:05Z"), fail_get=True)
        mine = a_site("20261102T1800Z", "2026-11-02T18:00:30Z")
        with self.assertRaises(IOError):
            p.publish(bucket, "b", site(mine), log=quiet, now=NOW)
        self.assertEqual(bucket.calls, [])

    def test_what_r2s_replaced_manifest_names_stays_for_that_publish(self):
        # A coverage mask (no stamp) the site's manifest no longer names: kept while R2's manifest still names it.
        old_mask, new_mask = "a-coverage-111.png", "a-coverage-222.png"
        r2 = dict(BASE, **{"observed/manifest.json": manifest("2026-11-02T17:45:00Z", [],
                                                              coverage={"frames": [{"image": old_mask}]}),
                           "observed/" + old_mask: b"old"})
        bucket = FakeBucket(r2)
        mine = dict(BASE, **{"observed/manifest.json": manifest("2026-11-02T17:55:00Z", [],
                                                                coverage={"frames": [{"image": new_mask}]}),
                             "observed/" + new_mask: b"new"})
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0)
        self.assertIn("observed/" + old_mask, bucket.objects, "a phone on R2's last manifest still finds it")
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0)
        self.assertNotIn("observed/" + old_mask, bucket.objects, "named by nothing on either side: gone")

    def test_the_changeovers_old_names_still_go_when_the_prune_says(self):
        # B-282's changeover (2026-10-30 03:37Z): unstamped cloud names, every stamped set standing past 135 minutes.
        stamped = {f"cloud/c-cloud-0060-{s}.png": b"c" for s in ("20261102T1400Z", "20261102T1500Z")}
        unstamped = {f"cloud/c-cloud-{m:04d}.png": b"u" for m in range(0, 600, 60)}
        cloud_manifest = manifest("2026-11-02T15:00:30Z", ["c-cloud-0060-20261102T1500Z.png"])
        bucket = FakeBucket(dict(BASE, **stamped, **unstamped, **{"cloud/manifest.json": cloud_manifest}))
        mine = dict(BASE, **stamped, **{"cloud/manifest.json": cloud_manifest})
        self.assertEqual(p.publish(bucket, "b", site(mine), log=quiet, now=NOW), 0)
        for key in unstamped:
            self.assertNotIn(key, bucket.objects)


class AnEmptyRestore(unittest.TestCase):
    """B-346: a run whose cache restore found nothing starts from an empty `public/`, and regrows."""

    WHEN = datetime.datetime(2026, 11, 2, 21, 6, tzinfo=datetime.timezone.utc)

    def bucket(self):
        """R2 as a whole site left it at 21:00Z: a forecast set, its predecessor, measured, nowcast, cloud, wind."""
        objects = {
            "manifest.json": json.dumps({"generatedAt": "2026-11-02T20:10:00Z",
                                         "frames": [{"image": "a-refc-0015-20261102T2010Z.png"}]}).encode(),
            "a-refc-0015-20261102T2010Z.png": b"forecast new",
            "a-refc-0015-20261102T1910Z.png": b"forecast before",
            "observed/manifest.json": json.dumps({"generatedAt": "2026-11-02T20:52:00Z",
                                                  "frames": [{"image": "n-20261102T2040Z-r1.png"}]}).encode(),
            "observed/n-20261102T2040Z-r1.png": b"measured 20:40",
            "nowcast/manifest.json": json.dumps({"generatedAt": "2026-11-02T20:55:00Z",
                                                 "frames": [{"image": "n-20261102T2055Z.png"}]}).encode(),
            "nowcast/n-20261102T2055Z.png": b"nowcast",
            "cloud/manifest.json": json.dumps({"generatedAt": "2026-11-02T20:12:00Z",
                                               "frames": [{"image": "c-cloud-0015-20261102T2010Z.png"}]}).encode(),
            "cloud/c-cloud-0015-20261102T2010Z.png": b"cloud",
            "wind/manifest.json": json.dumps({"generatedAt": "2026-11-02T20:12:00Z",
                                              "frames": [{"image": "c-wind-0015-20261102T2010Z.png"}]}).encode(),
            "wind/c-wind-0015-20261102T2010Z.png": b"wind",
            "lightning/index.json": json.dumps({"generatedAt": "2026-11-02T20:52:00Z", "cells": []}).encode(),
            "lightning/a.json": b"[]",
        }
        return FakeBucket(objects)

    def measured_site(self):
        """The measured job's site that run: the window redrawn, lightning, nothing else."""
        return {
            "observed/manifest.json": json.dumps({"generatedAt": "2026-11-02T21:05:00Z",
                                                  "frames": [{"image": "n-20261102T2040Z-r1.png"},
                                                             {"image": "n-20261102T2100Z-r1.png"}]}).encode(),
            "observed/n-20261102T2040Z-r1.png": b"measured 20:40",
            "observed/n-20261102T2100Z-r1.png": b"measured 21:00",
            "lightning/index.json": json.dumps({"generatedAt": "2026-11-02T21:05:00Z", "cells": []}).encode(),
            "lightning/b.json": b"[]",
        }

    def test_the_measured_copy_lands_at_once_and_holds_every_layer_it_lacks(self):
        bucket = self.bucket()
        before = dict(bucket.objects)
        logged = []
        self.assertEqual(p.publish(bucket, "b", site(self.measured_site()), log=logged.append, now=self.WHEN), 0)
        self.assertEqual(bucket.objects["observed/n-20261102T2100Z-r1.png"], b"measured 21:00", "the new frame")
        self.assertIn(b"21:05", bucket.objects["observed/manifest.json"])
        for key in ("manifest.json", "a-refc-0015-20261102T2010Z.png", "a-refc-0015-20261102T1910Z.png",
                    "nowcast/manifest.json", "nowcast/n-20261102T2055Z.png", "cloud/manifest.json",
                    "cloud/c-cloud-0015-20261102T2010Z.png", "wind/manifest.json", "wind/c-wind-0015-20261102T2010Z.png"):
            self.assertEqual(bucket.objects.get(key), before[key], key)
        held = [m for m in logged if "B-346" in m]
        self.assertEqual(len(held), 4, "the forecast, nowcast, cloud and wind, each said once")
        self.assertTrue(any("R2 check: the bucket holds this run's" in m for m in logged))

    def test_before_batch_13_the_same_publish_was_refused(self):
        # The rule this replaces, as it stood: the forecast's manifest required. Refused, R2 held whole, its
        # measured frames aging toward the 30 minutes a phone throws them away at.
        bucket = self.bucket()
        local = {k: hashlib.md5(v).hexdigest() for k, v in self.measured_site().items()}
        self.assertIsNotNone(p.check_site(local, ("manifest.json", "observed/manifest.json")))
        self.assertIsNone(p.check_site(local))
        self.assertEqual(p.publish(bucket, "b", site(self.measured_site()), log=quiet, now=self.WHEN), 0)

    def test_the_full_copy_once_the_forecast_is_drawn_replaces_it_and_keeps_the_sets_phones_may_hold(self):
        bucket = self.bucket()
        p.publish(bucket, "b", site(self.measured_site()), log=quiet, now=self.WHEN)
        full = dict(self.measured_site(), **{
            "manifest.json": json.dumps({"generatedAt": "2026-11-02T21:12:00Z",
                                         "frames": [{"image": "a-refc-0015-20261102T2112Z.png"}]}).encode(),
            "a-refc-0015-20261102T2112Z.png": b"forecast redrawn",
            "nowcast/manifest.json": json.dumps({"generatedAt": "2026-11-02T21:08:00Z",
                                                 "frames": [{"image": "n-20261102T2108Z.png"}]}).encode(),
            "nowcast/n-20261102T2108Z.png": b"nowcast new",
            "cloud/manifest.json": json.dumps({"generatedAt": "2026-11-02T21:13:00Z",
                                               "frames": [{"image": "c-cloud-0015-20261102T2112Z.png"}]}).encode(),
            "cloud/c-cloud-0015-20261102T2112Z.png": b"cloud new",
            "wind/manifest.json": json.dumps({"generatedAt": "2026-11-02T21:13:00Z",
                                              "frames": [{"image": "c-wind-0015-20261102T2112Z.png"}]}).encode(),
            "wind/c-wind-0015-20261102T2112Z.png": b"wind new",
        })
        logged = []
        later = self.WHEN + datetime.timedelta(minutes=15)
        self.assertEqual(p.publish(bucket, "b", site(full), log=logged.append, now=later), 0)
        self.assertIn(b"21:12", bucket.objects["manifest.json"])
        for key in ("a-refc-0015-20261102T2010Z.png", "cloud/c-cloud-0015-20261102T2010Z.png",
                    "wind/c-wind-0015-20261102T2010Z.png", "nowcast/n-20261102T2055Z.png"):
            self.assertIn(key, bucket.objects, f"{key}: a phone may still hold the manifest naming it")
        self.assertFalse(any("B-346" in m for m in logged), "nothing held once the site is whole")

    def test_a_cold_site_with_no_forecast_for_hours_never_takes_r2s(self):
        # NOMADS down through the empty restore: run after run the site lacks the forecast, cloud and wind.
        bucket = self.bucket()
        for minutes in (0, 15, 30, 45, 60, 120, 240):
            p.publish(bucket, "b", site(self.measured_site()), log=quiet,
                      now=self.WHEN + datetime.timedelta(minutes=minutes))
        for key in ("manifest.json", "a-refc-0015-20261102T2010Z.png", "cloud/manifest.json", "wind/manifest.json"):
            self.assertIn(key, bucket.objects, key)


class DeletesUnderTheRateLimit(unittest.TestCase):
    """B-332: a big delete batch finishes or is left for the next run, and the check still means something."""

    def big(self, n=770):
        """A bucket of the site plus n old wind names; `self.mine` the site, as big, so the size guard lets it through."""
        self.mine = dict(BASE, **{f"observed/x-{i:04d}.png": b"m%d" % i for i in range(n)})
        return dict(self.mine, **{f"wind/c-wind-{i:04d}.png": b"w" for i in range(n)})

    def test_deletes_go_sixteen_at_a_time_as_the_hourly_batches_always_have(self):
        # 1,562 deletes every forecast tick went 16 at a time without a throttle; fewer would lengthen every run.
        self.assertEqual(p.DELETE_WORKERS, 16)
        bucket = FakeBucket(self.big(200), delete_delay=0.005)
        self.assertEqual(p.publish(bucket, "b", site(self.mine), log=quiet, sleep=lambda s: None), 0)
        self.assertGreater(bucket.most_in_flight, 4, "many at once, not one or four")
        self.assertLessEqual(bucket.most_in_flight, p.DELETE_WORKERS)
        self.assertEqual(set(bucket.objects), set(self.mine))

    def test_the_2026_10_30_batch_replayed_finishes(self):
        # 770 deletes 16 at a time; R2 said "same object" to one key on both of the client's two tries.
        def throttle(key, in_flight, tries):
            return Throttled() if key == "wind/c-wind-0240.png" and tries < 2 else None
        bucket = FakeBucket(self.big(), throttle=throttle, delete_delay=0.0002)
        lines = []
        self.assertEqual(p.publish(bucket, "b", site(self.mine), log=lines.append, sleep=lambda s: None), 0, lines)
        self.assertEqual(set(bucket.objects), set(self.mine))
        self.assertFalse(any(l.startswith("::") for l in lines), lines)
        # The same bucket and batch through the stage as it was (every key once, the first failure stops it): red.
        bucket = FakeBucket(self.big(), throttle=throttle, delete_delay=0.0002)
        with self.assertRaises(RuntimeError):
            p.run_all(lambda c, b, r, k, pre: c.delete_object(Bucket=b, Key=k), bucket, "b", None,
                      sorted(k for k in bucket.objects if k.startswith("wind/")), 16, time.monotonic() + 60, "deleting")

    def test_a_throttled_delete_is_tried_again_with_backoff(self):
        waits = []
        bucket = FakeBucket(self.big(3), throttle=lambda key, n, tries: Throttled() if tries < 2 else None)
        self.assertEqual(p.publish(bucket, "b", site(self.mine), log=quiet, sleep=waits.append), 0)
        self.assertEqual(set(bucket.objects), set(self.mine))
        self.assertEqual(len(waits), 6, "two waits for each of the three keys")
        self.assertTrue(all(w >= p.DELETE_BACKOFF_S for w in waits))

    def test_429_and_slowdown_count_as_throttling_too(self):
        for err in (Throttled("SlowDown", 503), Throttled("TooManyRequests", 429), Throttled("Other", 429)):
            self.assertTrue(p.is_throttled(err), err.response)
        self.assertFalse(p.is_throttled(IOError("boom")))
        self.assertFalse(p.is_throttled(Throttled("AccessDenied", 403)))

    def test_deletes_still_throttled_are_left_for_the_next_run_with_a_warning(self):
        bucket = FakeBucket(self.big(10), throttle=lambda key, n, tries: Throttled() if key.endswith("0003.png") else None)
        lines = []
        self.assertEqual(p.publish(bucket, "b", site(self.mine), log=lines.append, sleep=lambda s: None), 0)
        self.assertIn("wind/c-wind-0003.png", bucket.objects)
        self.assertEqual(len(bucket.objects), len(self.mine) + 1)
        self.assertTrue(any(l.startswith("::warning::R2: 1 of 10 deletes left for the next run") for l in lines), lines)
        self.assertFalse(any(l.startswith("::error::") for l in lines), lines)
        # The next run's plan holds it again and, unthrottled, deletes it.
        bucket.throttle = None
        self.assertEqual(p.publish(bucket, "b", site(self.mine), log=quiet), 0)
        self.assertEqual(set(bucket.objects), set(self.mine))

    def test_the_deadline_during_deletes_leaves_the_rest_and_passes(self):
        bucket = FakeBucket(self.big(200), delete_delay=0.01)  # 200 / 16 x 10 ms: past a 50 ms deadline
        lines = []
        self.assertEqual(p.publish(bucket, "b", site(self.mine), log=lines.append, deadline_s=0.05,
                                   sleep=lambda s: None), 0)
        self.assertGreater(len(bucket.objects), len(self.mine), "some deletes were left")
        self.assertTrue(any("deletes left for the next run" in l for l in lines), lines)

    def test_a_delete_that_fails_for_another_reason_still_stops_red(self):
        bucket = FakeBucket(self.big(5), throttle=lambda key, n, tries: Throttled("AccessDenied", 403))
        with self.assertRaises(RuntimeError):
            p.publish(bucket, "b", site(self.mine), log=quiet, sleep=lambda s: None)

    def test_a_file_missing_after_the_publish_is_still_an_error(self):
        class Dropping(FakeBucket):
            def put_object(self, **kw):
                super().put_object(**kw)
                if kw["Key"] == "observed/n-1250.png":
                    del self.objects[kw["Key"]]
        lines = []
        objects = self.big(10)
        del objects["observed/n-1250.png"]  # so this run puts it, and the bucket drops it
        self.assertEqual(p.publish(Dropping(objects), "b", site(self.mine), log=lines.append, sleep=lambda s: None), 1)
        self.assertTrue(any(l.startswith("::error::R2 check: 1 files differ or are missing") for l in lines), lines)

    def test_an_extra_key_nobody_meant_to_keep_is_still_an_error(self):
        class Haunted(FakeBucket):
            def delete_object(self, Bucket, Key):
                super().delete_object(Bucket, Key)
                self.objects["wind/appeared.png"] = b"?"
        lines = []
        self.assertEqual(p.publish(Haunted(self.big(3)), "b", site(self.mine), log=lines.append, sleep=lambda s: None), 1)
        self.assertTrue(any("1 extra" in l for l in lines), lines)


class FarTierTests(unittest.TestCase):
    """The far tier under forecast-far/ (SeaWise D-447, plan section 3.5): each run draws its whole set into a
    fresh folder, with no carry, and R2's own listing judged by the keep rule keeps what phones may hold."""

    LAYERS = {"": "gulf-east-refc-0555", "regional/": "region-098-21-refc-0555",
              "wind/": "national-wind-0420", "cloud/": "national-cloud-0420"}
    T0 = datetime.datetime(2026, 12, 4, 13, 0, tzinfo=datetime.timezone.utc)

    def stamp(self, k):
        return (self.T0 + datetime.timedelta(hours=k)).strftime("%Y%m%dT%H%MZ")

    def far_site(self, k, layers=None):
        """The far job's fresh folder for the run drawn at hour k: one picture and a manifest per layer."""
        files = {}
        when = (self.T0 + datetime.timedelta(hours=k)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for layer, stem in self.LAYERS.items():
            if layers is not None and layer not in layers:
                continue
            image = f"{stem}-{self.stamp(k)}.png"
            files[layer + image] = f"{layer}{k}".encode()
            files[layer + "manifest.json"] = manifest(when, [image], tier="far")
        return files

    def in_bucket(self, bucket, k):
        """Whether R2 holds hour k's picture, layer by layer."""
        return {layer: f"forecast-far/{layer}{stem}-{self.stamp(k)}.png" in bucket.objects
                for layer, stem in self.LAYERS.items()}

    def publish(self, bucket, files, minutes_after, log=quiet):
        now = self.T0 + datetime.timedelta(minutes=minutes_after)
        return p.publish(bucket, "b", site(files), log=log, prefix="forecast-far/", now=now)

    def test_with_no_carry_r2_keeps_each_set_135_minutes_from_its_replacement(self):
        bucket = FakeBucket(BASE)
        for k in range(6):
            # Drawn at hour k from a fresh folder, published ten minutes later.
            self.assertEqual(self.publish(bucket, self.far_site(k), 60 * k + 10), 0, k)
            for older in range(k + 1):
                # Set `older` was replaced at hour older + 1; it stays while that is under 135 minutes ago.
                replaced = (60 * k + 10) - 60 * (older + 1) if older < k else None
                kept = replaced is None or replaced < 135
                self.assertEqual(self.in_bucket(bucket, older), {layer: kept for layer in self.LAYERS},
                                 f"publish {k}: set {older} replaced {replaced} minutes ago")
        for key in BASE:
            self.assertIn(key, bucket.objects, "nothing outside the prefix is touched")

    def test_every_manifest_a_phone_held_in_the_last_hour_names_pictures_r2_still_has(self):
        bucket = FakeBucket(BASE)
        held = []                                # (when it stopped being live, the keys its manifests named)
        for k in range(5):
            files = self.far_site(k)
            now = 60 * k + 10
            self.assertEqual(self.publish(bucket, files, now), 0)
            for stopped, keys in held:
                if now - stopped <= 60:
                    self.assertTrue(all(key in bucket.objects for key in keys), (k, stopped))
            held.append((now, {"forecast-far/" + key for key in files if not key.endswith("manifest.json")}))

    def test_a_layer_that_failed_this_run_is_left_as_r2_has_it(self):
        bucket = FakeBucket(BASE)
        self.assertEqual(self.publish(bucket, self.far_site(0), 10), 0)
        before = {k: v for k, v in bucket.objects.items() if k.startswith("forecast-far/wind/")}
        lines = []
        # The wind step failed: the next run's folder has no wind manifest.
        self.assertEqual(self.publish(bucket, self.far_site(1, layers=("", "regional/", "cloud/")), 70,
                                      log=lines.append), 0)
        self.assertEqual({k: v for k, v in bucket.objects.items() if k.startswith("forecast-far/wind/")}, before)
        self.assertTrue(self.in_bucket(bucket, 1)[""] and self.in_bucket(bucket, 1)["cloud/"])
        self.assertTrue(any("forecast-far/wind/manifest.json" in l and "B-346" in l for l in lines), lines)

    def test_without_its_manifest_the_far_tier_is_not_published_at_all(self):
        bucket = FakeBucket(BASE)
        files = {k: v for k, v in self.far_site(0).items() if k != "manifest.json"}
        self.assertEqual(self.publish(bucket, files, 10), 1)
        self.assertFalse(any(k.startswith("forecast-far/") for k in bucket.objects))

    def test_the_main_publish_with_its_ignore_never_touches_or_warns_of_the_far_tier(self):
        bucket = FakeBucket(BASE)
        self.assertEqual(self.publish(bucket, self.far_site(0), 10), 0)
        far_before = {k: v for k, v in bucket.objects.items() if k.startswith("forecast-far/")}
        lines = []
        self.assertEqual(p.publish(bucket, "b", site(BASE), log=lines.append,
                                   ignore=("forecast-regional/", "forecast-far/")), 0)
        self.assertEqual({k: v for k, v in bucket.objects.items() if k.startswith("forecast-far/")}, far_before)
        self.assertFalse(any("forecast-far" in l for l in lines), lines)

    def test_without_the_ignore_the_main_publish_would_hold_the_far_tier_and_warn_every_tick(self):
        # Why radar.yml's three publishes carry --ignore-prefix forecast-far/ (test_workflow pins them). Since
        # B-346 a layer the site lacks is held, so nothing is deleted; but every main publish would warn of the
        # four far layers as a site regrowing from nothing, which is not what is happening.
        bucket = FakeBucket(BASE)
        self.assertEqual(self.publish(bucket, self.far_site(0), 10), 0)
        far_before = {k: v for k, v in bucket.objects.items() if k.startswith("forecast-far/")}
        lines = []
        p.publish(bucket, "b", site(BASE), log=lines.append, ignore=("forecast-regional/",))
        self.assertEqual({k: v for k, v in bucket.objects.items() if k.startswith("forecast-far/")}, far_before)
        warned = [l for l in lines if "forecast-far/" in l and "B-346" in l]
        self.assertEqual(len(warned), 4, lines)

    def test_an_older_publication_never_replaces_a_newer_far_set(self):
        # Publication time only, as for every layer (B-331). That a far run is never replaced by an older RUN is the
        # far gate's opening check (far_gate.decide_far, "never rolled back"), not this publisher's (the reader, N5).
        bucket = FakeBucket(BASE)
        self.assertEqual(self.publish(bucket, self.far_site(1), 70), 0)
        newer = {k: v for k, v in bucket.objects.items() if k.startswith("forecast-far/")}
        # A set stamped the hour before, publishing late, leaves the newer set as it is.
        self.publish(bucket, self.far_site(0), 75)
        for key, body in newer.items():
            self.assertEqual(bucket.objects[key], body, key)

    def test_the_main_publish_never_lists_the_regional_or_far_keys(self):
        # The far tier's reader, S2: every far key in each main listing would add pages before the measured frames go up.
        bucket = FakeBucket(BASE)
        self.assertEqual(self.publish(bucket, self.far_site(0), 10), 0)
        bucket.objects["forecast-regional/manifest.json"] = b'{"frames":[]}'
        bucket.listed.clear()
        bucket.listings.clear()
        self.assertEqual(p.publish(bucket, "b", site(BASE), log=quiet, ignore=("forecast-regional/", "forecast-far/")), 0)
        self.assertTrue(bucket.listed, "it listed")
        self.assertFalse([k for k in bucket.listed if k.startswith(("forecast-far/", "forecast-regional/"))])
        self.assertIn(("", "/"), bucket.listings)
        self.assertFalse([pre for pre, _ in bucket.listings if pre.startswith(("forecast-far", "forecast-regional"))])

    def test_listing_by_folder_answers_as_listing_everything(self):
        objects = dict(BASE)
        objects.update(self.far_site(0))
        objects.update({"forecast-far/" + k: v for k, v in self.far_site(1).items()})
        objects.update({"forecast-regional/manifest.json": b"{}", "forecast-regional/r-refc-0015-x.png": b"r",
                        "forecasting.png": b"a root key that only looks like a prefix", "a/b/c/deep.json": b"{}",
                        "wind/manifest.json": b"{}", "wind/x-wind-0060-20261204T1300Z.png": b"w",
                        "/lead.json": b"a leading slash", "a//b": b"a doubled slash", "x/": b"a folder marker",
                        "forecast-far": b"a root key named as a folder"})
        ignores = ((), ("forecast-regional/",), ("forecast-regional/", "forecast-far/"), ("forecast-far/wind/",),
                   ("forecast",), ("a/b/",), ("/",), ("x/",))
        for bucket in (FakeBucket(objects), FakeBucket({}), FakeBucket({"only.json": b"{}"}), FakeBucket({"f/g": b"1"})):
            for ignore in ignores:
                self.assertEqual(p.remote_files(bucket, "b", "", ignore), p.listed(bucket, "b", "", ignore),
                                 (sorted(bucket.objects)[:3], ignore))
        bucket = FakeBucket(objects)
        self.assertEqual(p.remote_files(bucket, "b", "forecast-far/", ()), p.listed(bucket, "b", "forecast-far/", ()))

    def test_the_keep_rules_name_all_four_far_layers(self):
        for layer in ("forecast-far/", "forecast-far/regional/", "forecast-far/wind/", "forecast-far/cloud/"):
            self.assertEqual(p.KEEP_RULES[layer], (135, True, False), layer)


if __name__ == "__main__":
    unittest.main()
