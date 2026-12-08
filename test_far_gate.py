"""The far tier's gate, pinned (SeaWise 12-hour radar, D-447; plan section 3.3). No network.

`decide_far` and `check` are pure here (the network is stubbed); `MainTests` runs `main()` itself, which imports
`render` (numpy, eccodes): it runs wherever the renderer's packages are installed, as in every job that runs it.
"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

import cells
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



# The far tier as the code lays it out: the near tier's 21 close cells and its national frame, 24 leads each.
LAYOUT_CELLS = {n for n, _, _ in cells.FORECAST_CELL_ORIGINS} | {cells.NATIONAL_ID}
WHOLE = 24 * len(LAYOUT_CELLS)


def far_set(run="2026-12-04T13:00:00Z", frames=WHOLE):
    return manifest(run=run, frames=frames, cells=LAYOUT_CELLS)


def index_url(run, minutes):
    return f"https://nomads/{run}/{minutes}.idx"


class Net:
    """R2 and NOMADS as the check sees them, recording every question."""

    def __init__(self, far_answer=None, near_answer=None, f15=True):
        self.far_answer, self.near_answer, self.f15 = far_answer, near_answer, f15
        self.read, self.asked_nomads = [], []

    def read_manifest(self, url):
        self.read.append(url)
        return self.near_answer if url == far.NEAR_MANIFEST_URL else self.far_answer

    def published(self, urls):
        self.asked_nomads.append(list(urls))
        return self.f15


def args(**kw):
    base = vars(far_gate.parser().parse_args([]))
    base.update(kw)
    return argparse.Namespace(**base)


class CheckTests(unittest.TestCase):
    """`check`, the whole decision main() makes, with the real cell layout and the network stubbed (reader S1)."""

    def check(self, net, **kw):
        return far_gate.check(args(**kw), cells, STYLE, index_url, published_fn=net.published,
                              read_fn=net.read_manifest)

    def test_a_whole_far_set_for_the_near_run_draws_nothing_and_asks_nomads_nothing(self):
        net = Net(far_answer=far_set())
        draw, reason, run = self.check(net, run=RUN)
        self.assertEqual((draw, run), (False, RUN), reason)
        self.assertIn("current and whole", reason)
        self.assertEqual(net.read, [far.MANIFEST_URL])
        self.assertEqual(net.asked_nomads, [], "R2 first: NOMADS is asked only when R2 says draw (reader N1)")

    def test_the_whole_count_is_the_far_tiers_24_leads_not_the_near_tiers_36(self):
        self.assertEqual(WHOLE, 528)
        self.assertFalse(self.check(Net(far_answer=far_set(frames=528)), run=RUN)[0])
        self.assertTrue(self.check(Net(far_answer=far_set(frames=527)), run=RUN)[0], "one frame short is short")

    def test_an_older_far_run_is_drawn_for_the_near_run_once_f15_is_out(self):
        net = Net(far_answer=far_set(run="2026-12-04T12:00:00Z"))
        draw, reason, run = self.check(net, run=RUN)
        self.assertEqual((draw, run), (True, RUN), reason)
        self.assertEqual(net.asked_nomads, [[index_url(RUN, 885), index_url(RUN, 900)]])

    def test_f15_not_out_or_nomads_silent_draws_nothing(self):
        for f15 in (False, None):
            draw, reason, run = self.check(Net(far_answer=None, f15=f15), run=RUN)
            self.assertFalse(draw, f15)

    def test_nothing_published_draws_once_f15_is_out(self):
        self.assertTrue(self.check(Net(far_answer=None), run=RUN)[0])

    def test_a_newer_far_run_or_an_unreadable_manifest_draws_nothing_and_asks_nomads_nothing(self):
        for answer in (far_set(run="2026-12-04T14:00:00Z"), far_set(run="2026-12-04T14:00:00Z", frames=3), UNREADABLE):
            net = Net(far_answer=answer)
            self.assertFalse(self.check(net, run=RUN)[0])
            self.assertEqual(net.asked_nomads, [])

    def test_the_run_comes_from_the_near_manifest_on_disk_and_then_nothing_else(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "manifest.json")
            with open(path, "w") as f:
                json.dump({"runTime": "2026-12-04T11:00:00Z"}, f)
            net = Net(far_answer=None, near_answer={"runTime": "2026-12-04T15:00:00Z"})
            self.assertEqual(self.check(net, near_manifest=path)[2], "2026120411")
            missing = Net(far_answer=None, near_answer={"runTime": "2026-12-04T15:00:00Z"})
            draw, reason, run = self.check(missing, near_manifest=os.path.join(d, "gone.json"))
            self.assertEqual((draw, run), (False, None), "the job's own site, never R2's near run instead")
            self.assertEqual(missing.read, [])

    def test_with_no_run_and_no_near_manifest_r2s_near_run_is_used(self):
        net = Net(far_answer=None, near_answer={"runTime": "2026-12-04T15:00:00Z"})
        draw, reason, run = self.check(net)
        self.assertEqual((draw, run), (True, "2026120415"))
        self.assertEqual(net.read, [far.NEAR_MANIFEST_URL, far.MANIFEST_URL])

    def test_the_by_hand_default_is_r2s_near_manifest(self):
        self.assertEqual(far_gate.parser().parse_args([]).near_url, far.NEAR_MANIFEST_URL)


class WriteOutputTests(unittest.TestCase):

    def test_draw_and_run_for_the_next_steps(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "out")
            far_gate.write_output(path, True, RUN)
            far_gate.write_output(path, False, None)
            with open(path) as f:
                self.assertEqual(f.read(), f"draw=true\nrun={RUN}\ndraw=false\n")
        far_gate.write_output(None, True, RUN)   # no GITHUB_OUTPUT: nothing written, no crash


def renderer_packages():
    try:
        import eccodes  # noqa: F401
        import numpy  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 - not installed here
        return False


@unittest.skipUnless(renderer_packages(), "main() imports render, which needs the renderer's packages")
class MainTests(unittest.TestCase):
    """main() end to end, R2 and NOMADS stubbed, GITHUB_OUTPUT a temp file (the far tier's reader, S1)."""

    def setUp(self):
        # test_nowcast puts a stand-in for render in sys.modules when it loads; main() needs the real one, and the
        # stand-in goes back after (as test_coverage_mask does).
        self.stand_ins = {name: sys.modules.pop(name) for name in ("render",)
                          if name in sys.modules and getattr(sys.modules[name], "__file__", None) is None}

    def tearDown(self):
        sys.modules.update(self.stand_ins)

    def run_main(self, argv, net):
        import render
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "github-output")
            printed = io.StringIO()
            with mock.patch.object(far_gate, "read_manifest", net.read_manifest), \
                    mock.patch.object(far_gate, "published", net.published), \
                    mock.patch.dict(os.environ, {"GITHUB_OUTPUT": out}), contextlib.redirect_stdout(printed):
                self.assertEqual(far_gate.main(argv), 0)
            with open(out) as f:
                return f.read(), printed.getvalue(), render

    def test_a_whole_far_set_with_the_codes_own_style_writes_draw_false(self):
        import render
        import gate
        whole = far_set()
        whole.update(gate.style_now(render))
        written, printed, _ = self.run_main(["--run", RUN], Net(far_answer=whole))
        self.assertEqual(written, f"draw=false\nrun={RUN}\n")
        self.assertIn("current and whole", printed)

    def test_an_older_far_run_writes_draw_true_and_the_near_run(self):
        import render
        import gate
        older = far_set(run="2026-12-04T12:00:00Z")
        older.update(gate.style_now(render))
        net = Net(far_answer=older)
        written, printed, render = self.run_main(["--run", RUN], net)
        self.assertEqual(written, f"draw=true\nrun={RUN}\n")
        self.assertEqual(net.asked_nomads, [[render._url(RUN[:8], int(RUN[8:]), m, ".idx") for m in (885, 900)]])
        self.assertTrue(net.asked_nomads[0][0].endswith("hrrr.t13z.wrfsubhf15.grib2.idx"))
        self.assertTrue(net.asked_nomads[0][1].endswith("hrrr.t13z.wrfsfcf15.grib2.idx"))

    def test_f15_not_out_writes_draw_false(self):
        written, _, _ = self.run_main(["--run", RUN], Net(far_answer=None, f15=False))
        self.assertEqual(written, f"draw=false\nrun={RUN}\n")

    def test_run_as_forecast_yml_runs_it_every_tick(self):
        # The exact line in forecast.yml's forecast job (test_workflow pins it there): the near run from the job's own
        # manifest (the re-check reader's note 3: a renamed option would fail every tick, quietly).
        import render
        import gate
        with tempfile.TemporaryDirectory() as d:
            near = os.path.join(d, "manifest.json")
            with open(near, "w") as f:
                json.dump({"runTime": "2026-12-04T13:00:00Z"}, f)
            whole = far_set()
            whole.update(gate.style_now(render))
            written, printed, _ = self.run_main(["--near-manifest", near], Net(far_answer=whole))
            self.assertEqual(written, f"draw=false\nrun={RUN}\n")
            older = far_set(run="2026-12-04T12:00:00Z")
            older.update(gate.style_now(render))
            written, printed, _ = self.run_main(["--near-manifest", near], Net(far_answer=older))
            self.assertEqual(written, f"draw=true\nrun={RUN}\n")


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

    def quietly(self, call):
        """(the answer, what it printed): held back, or the workflow reads the warning as its own (as in
        test_publish_r2's secrets test)."""
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            answer = call()
        return answer, printed.getvalue()

    def test_a_404_is_nothing_published_and_any_other_answer_is_unreadable_and_said(self):
        url = far.MANIFEST_URL
        answer, printed = self.quietly(lambda: far_gate.read_manifest(url, opener_for({url: 404}, [])))
        self.assertIsNone(answer)
        self.assertEqual(printed, "", "nothing published yet is no fault")
        for bad in (403, 500, 503, urllib.error.URLError("down"), TimeoutError("slow"), b"<html>not json"):
            answer, printed = self.quietly(lambda: far_gate.read_manifest(url, opener_for({url: bad}, [])))
            self.assertIs(answer, UNREADABLE, bad)
            self.assertTrue(printed.startswith("::warning::"), (bad, printed))

    def test_nomads_lists_both_files_or_not_or_did_not_answer(self):
        # Three answers, told apart: yes, not yet (a 404), and no answer at all, which is said.
        a, b = "https://nomads/x.wrfsubhf15.grib2.idx", "https://nomads/x.wrfsfcf15.grib2.idx"
        self.assertIs(far_gate.published([a, b], opener_for({a: b"1", b: b"1"}, [])), True)
        for answers in ({a: b"1", b: 404}, {a: 404, b: b"1"}):
            answer, printed = self.quietly(lambda: far_gate.published([a, b], opener_for(answers, [])))
            self.assertIs(answer, False, answers)
            self.assertEqual(printed, "", "not yet is no fault: every tick between a near run and its f15 says it")
        for bad in (503, urllib.error.URLError("down")):
            answer, printed = self.quietly(lambda: far_gate.published([a, b], opener_for({a: b"1", b: bad}, [])))
            self.assertIsNone(answer, bad)
            self.assertTrue(printed.startswith("::warning::"), (bad, printed))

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
