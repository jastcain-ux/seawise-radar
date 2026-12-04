"""The far tier's gate, pinned (SeaWise 12-hour radar, D-447; plan section 3.3). Pure; no network."""
import argparse
import io
import json
import os
import tempfile
import unittest
import urllib.error

import far
import far_gate
from far_gate import UNREADABLE, decide_far

CELLS = {"gulf-west", "gulf-east", "national"}
STYLE = {"rampSteps": 96, "quantiser": "rgba", "palette": "twc-2-bands-r4", "smoothing": 0.7, "alpha": 255}
EXPECTED = 24 * len(CELLS)
RUN = "2026120413"


def manifest(run="2026-12-04T13:00:00Z", frames=EXPECTED, cells=CELLS, **style):
    m = {"runTime": run, "tier": "far", "cells": [{"id": c} for c in cells],
         "frames": [{"i": i} for i in range(frames)]}
    m.update(STYLE)
    m.update(style)
    return m


def gate(published=None, run=RUN, f15=True):
    return decide_far(published, CELLS, STYLE, run, f15, EXPECTED)


class FarGateTests(unittest.TestCase):

    def test_f15_not_yet_published_starts_nothing(self):
        draw, reason = gate(manifest(run="2026-12-04T12:00:00Z"), f15=False)
        self.assertFalse(draw)
        self.assertIn("f15", reason)

    def test_nomads_down_starts_nothing(self):
        draw, reason = gate(None, f15=None)
        self.assertFalse(draw, "not even with nothing published: the next tick asks again")
        self.assertIn("NOMADS", reason)

    def test_the_far_set_current_and_whole_starts_nothing(self):
        draw, reason = gate(manifest())
        self.assertFalse(draw, reason)

    def test_a_short_far_set_is_drawn_again_so_a_skipped_lead_is_retried(self):
        draw, reason = gate(manifest(frames=EXPECTED - 1))
        self.assertTrue(draw)
        self.assertIn("short", reason)

    def test_an_older_far_run_is_drawn_for_the_near_run(self):
        draw, reason = gate(manifest(run="2026-12-04T12:00:00Z"))
        self.assertTrue(draw)
        self.assertIn("newer run 2026120413", reason)

    def test_nothing_published_yet_is_drawn(self):
        self.assertTrue(gate(None)[0])

    def test_a_far_manifest_r2_would_not_give_starts_nothing(self):
        draw, reason = gate(UNREADABLE)
        self.assertFalse(draw)
        self.assertIn("could not be read", reason)

    def test_a_changed_layout_or_colour_rule_redraws_the_far_tier_too(self):
        self.assertTrue(gate(manifest(cells={"gulf-west", "national"}))[0])
        for key, value in [("palette", "twc-2-bands-r5"), ("rampSteps", 48), ("quantiser", "rgb"),
                           ("smoothing", 0.5), ("alpha", 200)]:
            draw, reason = gate(manifest(**{key: value}))
            self.assertTrue(draw, key)
            self.assertIn(key, reason)

    def test_no_near_run_starts_nothing(self):
        for run in (None, "", "20261204", "not-a-run"):
            draw, reason = gate(None, run=run)
            self.assertFalse(draw, run)
            self.assertIn("no near run", reason)

    def test_a_far_set_newer_than_the_near_run_is_never_rolled_back(self):
        # The near job's site came from an older carry (B-331): it must not draw the older run over the far tier,
        # short or whole.
        for frames in (EXPECTED, EXPECTED - 5):
            draw, reason = gate(manifest(run="2026-12-04T14:00:00Z", frames=frames))
            self.assertFalse(draw, frames)
            self.assertIn("never rolled back", reason)

    def test_the_far_gate_counts_the_far_tiers_frames(self):
        # main() counts 24 leads by the cells the code lays out; a set of the near tier's 36 leads is not "short".
        self.assertEqual(len(far.RADAR_MINUTES), 24)
        self.assertFalse(gate(manifest(frames=EXPECTED))[0])


class Answer:
    def __init__(self, body):
        self.body = body

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def opener_for(answers, seen):
    """A urlopen standing in for the network: answers[url without query] is bytes, an int (an HTTP error) or an
    exception."""

    def opener(req, timeout=None):
        seen.append(req)
        url = req.full_url.split("?")[0]
        got = answers[url]
        if isinstance(got, int):
            raise urllib.error.HTTPError(req.full_url, got, "error", None, io.BytesIO(b""))
        if isinstance(got, Exception):
            raise got
        return Answer(got)
    return opener


class ReadingTests(unittest.TestCase):

    def test_the_far_manifest_is_read_past_the_edge_cache_and_names_its_client(self):
        seen = []
        got = far_gate.read_manifest(far.MANIFEST_URL, opener_for({far.MANIFEST_URL: json.dumps(manifest()).encode()},
                                                                  seen))
        self.assertEqual(got["runTime"], "2026-12-04T13:00:00Z")
        self.assertRegex(seen[0].full_url, r"\?t=\d+$", "a fresh query, as the app's freshQuery() asks")
        self.assertEqual(seen[0].get_header("User-agent"), far.USER_AGENT,
                         "Cloudflare refuses Python's own User-Agent with a 403 (error 1010)")

    def test_a_404_is_nothing_published_and_any_other_answer_is_unreadable(self):
        url = far.MANIFEST_URL
        self.assertIsNone(far_gate.read_manifest(url, opener_for({url: 404}, [])))
        for bad in (403, 500, 503, urllib.error.URLError("down"), TimeoutError("slow")):
            self.assertIs(far_gate.read_manifest(url, opener_for({url: bad}, [])), UNREADABLE, bad)
        self.assertIs(far_gate.read_manifest(url, opener_for({url: b"<html>not json"}, [])), UNREADABLE)

    def test_nomads_lists_both_files_or_not_or_did_not_answer(self):
        # Three answers, told apart: yes, not yet (a 404), and no answer at all.
        a, b = "https://nomads/x.wrfsubhf15.grib2.idx", "https://nomads/x.wrfsfcf15.grib2.idx"
        self.assertIs(far_gate.published([a, b], opener_for({a: b"1", b: b"1"}, [])), True)
        self.assertIs(far_gate.published([a, b], opener_for({a: b"1", b: 404}, [])), False)
        self.assertIs(far_gate.published([a, b], opener_for({a: 404, b: b"1"}, [])), False)
        self.assertIsNone(far_gate.published([a, b], opener_for({a: b"1", b: 503}, [])))
        self.assertIsNone(far_gate.published([a, b], opener_for({a: urllib.error.URLError("down"), b: b"1"}, [])))

    def test_the_files_asked_hold_the_last_quarter_hours_and_the_last_hour(self):
        # 885 lives in wrfsubhf15 (with 855 and 870), 900 in wrfsfcf15, which wind and cloud read too.
        self.assertEqual(far_gate.last_file_minutes(), [885, 900])


class NearRunTests(unittest.TestCase):

    def args(self, **kw):
        base = {"run": "", "near_manifest": "", "near_url": ""}
        base.update(kw)
        return argparse.Namespace(**base)

    def test_the_run_handed_in_wins(self):
        self.assertEqual(far_gate.near_run(self.args(run=" 2026120413 ", near_manifest="/nowhere")), "2026120413")

    def test_else_the_near_manifest_on_disk(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "manifest.json")
            with open(path, "w") as f:
                json.dump({"runTime": "2026-12-04T11:00:00Z"}, f)
            self.assertEqual(far_gate.near_run(self.args(run="bad", near_manifest=path)), "2026120411")
            self.assertIsNone(far_gate.near_run(self.args(near_manifest=os.path.join(d, "none.json"))))
            with open(path, "w") as f:
                f.write("{not json")
            self.assertIsNone(far_gate.near_run(self.args(near_manifest=path)))


if __name__ == "__main__":
    unittest.main()
