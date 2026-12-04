"""The far tier's leads, its manifests' own words, and one download per lead (SeaWise D-447, D-448). Pure; no network.

The plan is the app repo's docs/plans/2026-12-04-radar-12-hour.md, sections 2 and 3.
"""
import os
import re
import shutil
import tempfile
import unittest
import urllib.error

import far
import grib_cache

HERE = os.path.dirname(os.path.abspath(__file__))


def source(name):
    with open(os.path.join(HERE, name)) as f:
        return f.read()


class LeadTests(unittest.TestCase):

    def test_the_far_radar_leads_are_f09_15_to_f15_every_quarter_hour(self):
        self.assertEqual(len(far.RADAR_MINUTES), 24)
        self.assertEqual((far.RADAR_MINUTES[0], far.RADAR_MINUTES[-1]), (555, 900))
        self.assertEqual({b - a for a, b in zip(far.RADAR_MINUTES, far.RADAR_MINUTES[1:])}, {15})

    def test_wind_and_cloud_far_hours_are_f07_to_f15(self):
        self.assertEqual(far.FIELD_MINUTES, [420, 480, 540, 600, 660, 720, 780, 840, 900])

    def test_the_near_tiers_leads_are_untouched(self):
        # The near job's lists, as deployed at 517aa9f4: f00:15 to f09, and wind and cloud f00 to f06.
        self.assertIn("\nFORECAST_MINUTES = list(range(15, 9 * 60 + 1, 15))\n", source("render.py"))
        for name in ("wind.py", "cloud.py"):
            self.assertIn("\nLEAD_MINUTES = list(range(0, 6 * 60 + 1, 60))\n", source(name), name)

    def test_the_far_radar_starts_where_the_near_ends_with_no_gap_and_no_overlap(self):
        near = list(range(15, 9 * 60 + 1, 15))
        self.assertEqual(far.RADAR_MINUTES[0], near[-1] + 15)
        self.assertFalse(set(near) & set(far.RADAR_MINUTES))

    def test_twelve_hours_ahead_reach_f15_at_the_apps_three_hour_stale_bound(self):
        # A picture for now + x comes from lead x + the run's age; the app draws a run up to 3 hours old.
        self.assertGreaterEqual(max(far.RADAR_MINUTES), (12 + 3) * 60)
        self.assertGreaterEqual(max(far.FIELD_MINUTES), (12 + 3) * 60)

    def test_wind_and_cloud_take_the_far_hours_with_leads_far(self):
        for name in ("wind.py", "cloud.py"):
            text = source(name)
            self.assertIn("FAR_LEAD_MINUTES = far.FIELD_MINUTES", text, name)
            self.assertIn('leads = FAR_LEAD_MINUTES if args.leads == "far" else LEAD_MINUTES', text, name)
            self.assertIn("for minutes in leads:", text, name)
            self.assertIn('far.mark(manifest, leads)', text, name)

    def test_the_radar_takes_the_far_leads_with_leads_far(self):
        text = source("render.py")
        self.assertIn('return list(far.RADAR_MINUTES) if name == "far" else list(FORECAST_MINUTES)', text)
        self.assertIn("far.mark(manifest, leads, tier=None if args.regional else far.TIER)", text)
        # A run is chosen by its last far lead when no run is handed in, not by f09.
        self.assertIn("day, run = chosen_run(last_minutes=max(tier_leads))", text)


class ManifestWordTests(unittest.TestCase):

    def test_the_far_manifest_says_its_tier_and_lead_range(self):
        m = far.mark({"runTime": "2026-12-04T13:00:00Z", "frames": []}, far.RADAR_MINUTES)
        self.assertEqual(m["tier"], "far")
        self.assertEqual(m["leadRange"], {"firstMinutes": 555, "lastMinutes": 900, "stepMinutes": 15})
        self.assertEqual(m["runTime"], "2026-12-04T13:00:00Z", "the run time stays, the honesty rule")

    def test_the_regional_pictures_keep_their_own_tier(self):
        m = far.mark({"tier": "regional"}, far.RADAR_MINUTES, tier=None)
        self.assertEqual(m["tier"], "regional")
        self.assertEqual(m["leadRange"]["lastMinutes"], 900)

    def test_wind_and_cloud_say_hourly(self):
        self.assertEqual(far.lead_range(far.FIELD_MINUTES),
                         {"firstMinutes": 420, "lastMinutes": 900, "stepMinutes": 60})

    def test_run_keys(self):
        self.assertEqual(far.run_of("2026-12-04T13:00:00Z"), "2026120413")
        for bad in (None, "", "2026-12-04", "garbage-time-here", 2026120413, "2026-12-04T25:00:00Z"):
            self.assertIsNone(far.run_of(bad), bad)
        self.assertTrue(far.is_run("2026120400"))
        for bad in ("", "202612041", "20261204133", "2026120424", "abcdefghij", None):
            self.assertFalse(far.is_run(bad), bad)

    def test_the_tier_lives_under_its_own_prefix_on_r2s_host(self):
        self.assertEqual(far.PREFIX, "forecast-far/")
        self.assertEqual(far.MANIFEST_URL, "https://radar.seawiseweather.com/forecast-far/manifest.json")
        self.assertNotIn("Python-urllib", far.USER_AGENT)


class FakeNOMADS:
    """Answers each request with bytes named by its URL and Range, as long as a closed range asks (or `short`
    bytes fewer), counting what was asked."""

    def __init__(self, fail=(), short=0):
        self.asked = []
        self.fail = set(fail)
        self.short = short

    def __call__(self, req, timeout=None):
        key = (req.full_url, req.get_header("Range"))
        self.asked.append(key)
        if req.full_url in self.fail:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", None, None)
        body = f"{req.full_url}|{req.get_header('Range')}".encode()
        span = re.fullmatch(r"bytes=(\d+)-(\d+)", req.get_header("Range") or "")
        if span:
            length = int(span.group(2)) - int(span.group(1)) + 1 - self.short
            body = (body * (length // len(body) + 1))[:length]

        class Answer:
            def read(self):
                return body
        return Answer()


IDX = "https://nomads.example/hrrr.t13z.wrfsfcf10.grib2.idx"
GRIB = "https://nomads.example/hrrr.t13z.wrfsfcf10.grib2"


class OneDownloadPerLeadTests(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_a_second_tier_reads_the_local_copy(self):
        nomads = FakeNOMADS()
        close = [grib_cache.get(IDX, root=self.root, opener=nomads),
                 grib_cache.get(GRIB, (100, 199), root=self.root, opener=nomads)]
        regional = [grib_cache.get(IDX, root=self.root, opener=nomads),
                    grib_cache.get(GRIB, (100, 199), root=self.root, opener=nomads)]
        self.assertEqual(close, regional, "the same bytes for every tier")
        self.assertEqual(nomads.asked, [(IDX, None), (GRIB, "bytes=100-199")], "one download each")

    def test_wind_and_cloud_on_the_same_hour_read_its_index_once(self):
        nomads = FakeNOMADS()
        for _ in ("REFC", "UGRD", "VGRD", "TCDC"):
            grib_cache.get(IDX, root=self.root, opener=nomads)
        grib_cache.get(GRIB, (200, 299), root=self.root, opener=nomads)
        grib_cache.get(GRIB, (300, 399), root=self.root, opener=nomads)
        self.assertEqual(nomads.asked, [(IDX, None), (GRIB, "bytes=200-299"), (GRIB, "bytes=300-399")],
                         "each record is its own range; the index is one download")

    def test_a_refusal_is_never_kept_and_is_asked_again(self):
        nomads = FakeNOMADS(fail={IDX})
        for _ in range(2):
            with self.assertRaises(urllib.error.HTTPError):
                grib_cache.get(IDX, root=self.root, opener=nomads)
        self.assertEqual(len(nomads.asked), 2)
        self.assertEqual(os.listdir(self.root), [], "nothing written for a refused answer")

    def test_a_download_that_breaks_leaves_no_copy(self):
        class Broken(FakeNOMADS):
            def __call__(self, req, timeout=None):
                self.asked.append(req.full_url)

                class Answer:
                    def read(self):
                        raise ConnectionResetError("cut")
                return Answer()
        nomads = Broken()
        with self.assertRaises(ConnectionResetError):
            grib_cache.get(GRIB, (0, 99), root=self.root, opener=nomads)
        self.assertEqual(os.listdir(self.root), [])

    def test_a_range_that_came_back_short_is_used_once_and_never_kept(self):
        # A file still growing can answer a closed range with fewer bytes: that reader gets them, as before the
        # cache, and the next asks NOMADS again instead of reading a short copy (the far tier's reader, N7).
        nomads = FakeNOMADS(short=10)
        first = grib_cache.get(GRIB, (100, 199), root=self.root, opener=nomads)
        self.assertEqual(len(first), 90)
        grib_cache.get(GRIB, (100, 199), root=self.root, opener=nomads)
        self.assertEqual(len(nomads.asked), 2)
        self.assertEqual(os.listdir(self.root), [])

    def test_a_copy_that_cannot_be_written_costs_only_the_copy(self):
        blocked = os.path.join(self.root, "not-a-folder")
        with open(blocked, "w") as f:
            f.write("a file where the copies would go")
        nomads = FakeNOMADS()
        body = grib_cache.get(GRIB, (0, 99), root=blocked, opener=nomads)
        self.assertEqual(len(body), 100, "the answer still reaches the renderer")
        self.assertEqual(len(nomads.asked), 1)

    def test_without_a_cache_every_read_asks_nomads_as_the_near_tier_always_has(self):
        nomads = FakeNOMADS()
        for _ in range(3):
            grib_cache.get(GRIB, (100, 199), root=None, opener=nomads)
        self.assertEqual(len(nomads.asked), 3)

    def test_the_cache_is_named_by_the_environment_alone(self):
        self.assertIsNone(grib_cache.directory({}))
        self.assertIsNone(grib_cache.directory({"HRRR_CACHE_DIR": "  "}))
        self.assertEqual(grib_cache.directory({"HRRR_CACHE_DIR": "/tmp/x"}), "/tmp/x")

    def test_render_reads_nomads_through_the_cache(self):
        text = source("render.py")
        body = text[text.index("def _get("):text.index("def refc_byte_range(")]
        self.assertIn("grib_cache.get(url, byte_range, timeout, root=grib_cache.directory())", body)
        # wind and cloud read through render._get, so they share it.
        self.assertIn("render._get(url, timeout=30)", source("wind.py"))
        self.assertIn("raw = render._get(render._url(day, run, minutes), (lo, hi))", source("wind.py"))

    def test_the_range_header_is_nomads_own_form(self):
        nomads = FakeNOMADS()
        grib_cache.get(GRIB, (5, ""), root=self.root, opener=nomads)
        self.assertEqual(nomads.asked, [(GRIB, "bytes=5-")], "a last record's open-ended range, as before")


if __name__ == "__main__":
    unittest.main()
