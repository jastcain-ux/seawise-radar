"""Whether Canada's feed is in NOAA's mosaic (SeaWise B-345), on stand-in grids laid out as MRMS's. No network, no eccodes."""
import datetime
import math
import unittest

import numpy as np

import canada

# MRMS's CONUS grid, coarsened to 0.05 degrees so a test grid is small: the same corner, scan and longitude convention.
META = {"Ni": 1400, "Nj": 700, "latitudeOfFirstGridPointInDegrees": 54.995,
        "longitudeOfFirstGridPointInDegrees": 230.005, "iDirectionIncrementInDegrees": 0.05,
        "jDirectionIncrementInDegrees": 0.05, "jScansPositively": 0}


def grid(fill):
    return np.full((META["Nj"], META["Ni"]), fill, dtype=float)


def blank_out(values, radars, share=1.0):
    """-999 at the first `share` of each named radar's witness points: that radar's water no longer covered."""
    for radar in radars:
        points = canada.WITNESSES[radar]
        for lat, lon in points[:math.ceil(len(points) * share)]:
            row = round((META["latitudeOfFirstGridPointInDegrees"] - lat) / META["jDirectionIncrementInDegrees"])
            col = round((lon - (META["longitudeOfFirstGridPointInDegrees"] - 360)) / META["iDirectionIncrementInDegrees"])
            values[row, col] = -999.0
    return values


class FeedTests(unittest.TestCase):

    def test_covered_water_at_every_witness_reads_the_feed_in(self):
        feed, radars = canada.in_mosaic(grid(-99.0), META)
        self.assertTrue(feed)
        self.assertEqual(set(radars), set(canada.WITNESSES))
        self.assertTrue(all(radars.values()))

    def test_an_echo_counts_as_covered_too(self):
        self.assertTrue(canada.in_mosaic(grid(35.0), META)[0])

    def test_a_lost_feed_reads_out_as_2023_did(self):
        # 2023-08-01 00:00Z, inside MRMS's outage of Canada's feed: every witness point -999 (the lane's sample file).
        feed, radars = canada.in_mosaic(grid(-999.0), META)
        self.assertFalse(feed)
        self.assertFalse(any(radars.values()))

    def test_one_radar_down_does_not_take_the_feed_out(self):
        values = blank_out(grid(-99.0), ["CASRF"])
        feed, radars = canada.in_mosaic(values, META)
        self.assertTrue(feed)
        self.assertFalse(radars["CASRF"])
        self.assertEqual(sum(radars.values()), len(canada.WITNESSES) - 1)

    def test_two_witnesses_down_read_out(self):
        # The loud side: two absent is no longer a maintenance visit (the promise-check reader's S2).
        feed, radars = canada.in_mosaic(blank_out(grid(-99.0), ["CASLA", "CASRF"]), META)
        self.assertFalse(feed)
        self.assertEqual(sum(radars.values()), len(canada.WITNESSES) - 2)
        self.assertFalse(canada.in_mosaic(blank_out(grid(-99.0), ["CASPG", "CASMB"]), META)[0])

    def test_the_western_witnesses_alone_never_read_the_feed_in(self):
        # Only CASLA and CASRF lie inside the box where the app counts Canada's radars: the five western ones and
        # Nova Scotia's present while those two are lost reads out, so Isle Royale stays grey.
        self.assertFalse(canada.in_mosaic(blank_out(grid(-99.0), ["CASLA", "CASRF"]), META)[0])
        self.assertTrue(canada.in_mosaic(blank_out(grid(-99.0), ["CASLA"]), META)[0])

    def test_a_radar_is_present_with_half_its_points_covered_and_absent_with_fewer(self):
        radar = "CASCV"
        n = len(canada.WITNESSES[radar])
        half = blank_out(grid(-99.0), [radar], share=(n - math.ceil(n / 2)) / n)
        self.assertTrue(canada.in_mosaic(half, META)[1][radar])
        fewer = blank_out(grid(-99.0), [radar], share=(n - math.ceil(n / 2) + 1) / n)
        self.assertFalse(canada.in_mosaic(fewer, META)[1][radar])

    def test_a_grid_that_does_not_reach_the_witnesses_reads_out(self):
        # A grid laid out elsewhere (a cropped or moved mosaic): every point outside it, so nothing is known.
        meta = dict(META, Nj=200)                     # 54.995N down to 45N only: every witness still inside
        meta_south = dict(META, latitudeOfFirstGridPointInDegrees=40.0, Nj=400)
        self.assertFalse(canada.in_mosaic(np.full((400, META["Ni"]), -99.0), meta_south)[0])
        self.assertTrue(canada.in_mosaic(np.full((200, META["Ni"]), -99.0), meta)[0])

    def test_a_grid_scanning_north_reads_the_same_points(self):
        south_first = dict(META, latitudeOfFirstGridPointInDegrees=20.005, jScansPositively=1)
        values = grid(-999.0)
        for points in canada.WITNESSES.values():
            for lat, lon in points:
                row = round((lat - 20.005) / 0.05)
                col = round((lon + 129.995) / 0.05)
                values[row, col] = -99.0
        self.assertTrue(all(canada.in_mosaic(values, south_first)[1].values()))
        self.assertFalse(canada.in_mosaic(values, META)[0], "read north-first, the same array is the wrong cells")

    def test_nan_counts_as_not_covered(self):
        self.assertFalse(canada.in_mosaic(grid(np.nan), META)[0])


class TableTests(unittest.TestCase):

    def test_eight_witnesses_spread_across_the_border(self):
        self.assertEqual(sorted(canada.WITNESSES), ["CASCL", "CASCV", "CASLA", "CASMB", "CASPG", "CASRA", "CASRF",
                                                    "CASSM"])
        lons = [lon for points in canada.WITNESSES.values() for _, lon in points]
        self.assertLess(min(lons), -120)
        self.assertGreater(max(lons), -65)

    def test_every_point_is_inside_mrms_grid_with_a_margin(self):
        for radar, points in canada.WITNESSES.items():
            self.assertGreaterEqual(len(points), 5, radar)
            for lat, lon in points:
                self.assertTrue(20.1 <= lat <= 54.9 and -129.9 <= lon <= -60.1, (radar, lat, lon))


class BlockTests(unittest.TestCase):
    """observed.canada_block, without observed.py's GRIB reader (the function under test needs none)."""

    WHEN = datetime.datetime(2026, 11, 2, 23, 40, tzinfo=datetime.timezone.utc)

    def setUp(self):
        import sys
        self.stand_ins = {name: sys.modules.pop(name) for name in ("observed", "render")
                          if name in sys.modules and getattr(sys.modules[name], "__file__", None) is None}
        try:
            import observed
        except ImportError as err:                       # no eccodes on this machine
            self.skipTest(f"observed.py cannot load here: {err}")
        self.observed = observed

    def tearDown(self):
        import sys
        sys.modules.update(getattr(self, "stand_ins", {}))

    def test_a_step_read_writes_its_time_and_the_answer(self):
        block = self.observed.canada_block((self.WHEN, grid(-99.0), META), None)
        self.assertEqual(block["observedTime"], "2026-11-02T23:40:00Z")
        self.assertIs(block["inMosaic"], True)
        self.assertEqual(set(block["radars"]), set(canada.WITNESSES))

    def test_no_step_read_keeps_the_last_block_and_its_time(self):
        last = {"observedTime": "2026-11-02T23:30:00Z", "inMosaic": True, "radars": {}}
        self.assertEqual(self.observed.canada_block(None, last), last)
        self.assertIsNone(self.observed.canada_block(None, None))
        self.assertIsNone(self.observed.canada_block(None, "not a block"))

    def test_an_older_step_read_to_mend_a_frame_never_turns_the_block_back(self):
        last = {"observedTime": "2026-11-02T23:40:00Z", "inMosaic": False, "radars": {}}
        older = self.WHEN - datetime.timedelta(minutes=10)
        self.assertEqual(self.observed.canada_block((older, grid(-99.0), META), last), last)
        newer = self.WHEN + datetime.timedelta(minutes=10)
        self.assertIs(self.observed.canada_block((newer, grid(-99.0), META), last)["inMosaic"], True)


if __name__ == "__main__":
    unittest.main()
