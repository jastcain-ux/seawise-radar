"""The lightning stamp a run writes (SeaWise L-05, B-346). No network."""
import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import unittest

import lightning

NOW = datetime.datetime(2026, 11, 2, 21, 7, 30, tzinfo=datetime.timezone.utc)


class StampTests(unittest.TestCase):

    def test_a_run_that_read_files_stamps_now(self):
        self.assertEqual(lightning.stamp_to_write(True, "2026-11-02T20:52:10Z", NOW), "2026-11-02T21:07:30Z")
        self.assertEqual(lightning.stamp_to_write(True, None, NOW), "2026-11-02T21:07:30Z")

    def test_a_run_that_read_nothing_carries_the_last_stamp(self):
        self.assertEqual(lightning.stamp_to_write(False, "2026-11-02T20:52:10Z", NOW), "2026-11-02T20:52:10Z")

    def test_a_run_that_read_nothing_with_no_stamp_writes_nothing(self):
        # After an empty restore with the satellites silent: until batch 13 this stamped empty cells now, which R2,
        # taking a regrowing site since B-346, would have published over real strikes (the promise-check reader's S1).
        self.assertIsNone(lightning.stamp_to_write(False, None, NOW))
        self.assertIsNone(lightning.stamp_to_write(False, "", NOW))



class SilentSatellitesTests(unittest.TestCase):
    """main() with both satellites listing nothing (recent_keys stubbed): what lands on disk."""

    def run_main(self, out):
        saved, argv = lightning.recent_keys, sys.argv
        lightning.recent_keys = lambda bucket, minutes, now: ([], False)
        sys.argv = ["lightning.py", "--out", out]
        try:
            with contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(io.StringIO()):
                lightning.main()
        finally:
            lightning.recent_keys, sys.argv = saved, argv
        return printed.getvalue()

    def test_after_an_empty_restore_nothing_is_written_and_the_run_says_so(self):
        out = os.path.join(tempfile.mkdtemp(), "lightning")
        printed = self.run_main(out)
        self.assertFalse(os.path.exists(os.path.join(out, "index.json")),
                         "no index: R2 holds its own lightning and Pages deploys no site without one")
        self.assertEqual([n for n in os.listdir(out) if n.endswith(".json")] if os.path.isdir(out) else [], [])
        self.assertIn("::error::lightning:", printed)
        self.assertIn("B-346", printed)
        self.assertTrue(lightning._FETCH_FAILED, "the step still fails, so the run records it")

    def test_a_carried_index_keeps_its_stamp(self):
        out = tempfile.mkdtemp()
        with open(os.path.join(out, "index.json"), "w") as f:
            json.dump({"generatedAt": "2026-11-02T20:52:10Z", "cells": []}, f)
        self.run_main(out)
        with open(os.path.join(out, "index.json")) as f:
            index = json.load(f)
        self.assertEqual(index["generatedAt"], "2026-11-02T20:52:10Z")
        self.assertTrue(index["fetchFailed"])


if __name__ == "__main__":
    unittest.main()
