"""The render workflow's jobs, pinned (SeaWise B-20: the nowcast in a job of its own). Pure; no network, no YAML library.

The runner has no YAML parser installed, so the jobs are read off the file's own layout: a job is a two-space
key under `jobs:`, its `needs:` and `if:` are four-space keys, its steps are six-space list items.
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def jobs_of(path):
    """{job: {"needs": [..], "if": str or None, "text": its lines, "steps": [step names or uses]}}."""
    with open(os.path.join(HERE, path)) as f:
        lines = f.read().split("\n")
    start = lines.index("jobs:")
    jobs, current = {}, None
    for line in lines[start + 1:]:
        m = re.match(r"^  ([a-z0-9-]+):$", line)
        if m:
            current = jobs.setdefault(m.group(1), {"needs": [], "if": None, "text": [], "steps": []})
            continue
        if current is None:
            continue
        current["text"].append(line)
        m = re.match(r"^    needs: (.+)$", line)
        if m:
            current["needs"] = [n.strip() for n in m.group(1).strip("[]").split(",")]
        m = re.match(r"^    if: (.+)$", line)
        if m:
            current["if"] = m.group(1)
        m = re.match(r"^      - (?:name|uses): (.+)$", line)
        if m:
            current["steps"].append(m.group(1))
    for job in jobs.values():
        job["text"] = "\n".join(job["text"])
    return jobs


class NowcastJobTests(unittest.TestCase):

    def setUp(self):
        self.jobs = jobs_of(os.path.join(".github", "workflows", "radar.yml"))

    def test_the_measured_half_publishes_without_waiting_for_the_nowcast(self):
        measured = self.jobs["measured"]
        self.assertNotIn("nowcast.py", measured["text"])
        self.assertNotIn("public/nowcast", measured["text"])
        self.assertIn("python prune.py --dir public/observed --keep-newer-than 180", measured["text"])
        self.assertEqual(self.jobs["deploy-measured"]["needs"], ["measured"])
        self.assertEqual(self.jobs["r2-measured"]["needs"], ["measured"])

    def test_the_nowcast_job_draws_from_the_measured_files_and_prunes_after(self):
        nowcast = self.jobs["nowcast"]
        self.assertEqual(nowcast["needs"], ["measured"])
        steps = nowcast["steps"]
        order = ["Take the files from the measured job",
                 "Render the nowcast from the last two measured frames",
                 "Prune projected frames the timeline can no longer reach, an hour after",
                 "Carry the frames to the next run (nowcast)",
                 "Hand the files to the forecast job",
                 "Publish the measured half with the nowcast"]
        self.assertEqual([s for s in steps if s in order], order)
        self.assertIn("name: public-after-measured", nowcast["text"])
        self.assertIn("python nowcast.py --out public/nowcast", nowcast["text"])
        self.assertIn("python prune.py --dir public/nowcast --keep-newer-than 70", nowcast["text"])
        self.assertIn("-nowcast\n", nowcast["text"] + "\n")
        self.assertIn("name: public-after-nowcast", nowcast["text"])
        self.assertIn("name: pages-nowcast", nowcast["text"])

    def test_a_failed_nowcast_render_does_not_stop_the_job(self):
        text = self.jobs["nowcast"]["text"]
        render = text[text.index("- name: Render the nowcast"):text.index("- name: Prune projected")]
        self.assertIn("continue-on-error: true", render)

    def test_the_nowcast_job_holds_no_pages_or_identity_token(self):
        text = self.jobs["nowcast"]["text"]
        self.assertIn("permissions:\n      contents: read", text)
        self.assertNotIn("pages: write", text)
        self.assertNotIn("id-token", text)

    def test_the_forecast_takes_the_nowcast_files_or_the_measured_ones_when_the_nowcast_job_failed(self):
        forecast = self.jobs["forecast"]
        self.assertEqual(forecast["needs"], ["measured", "nowcast"])
        self.assertIn("!cancelled()", forecast["if"])
        self.assertIn("needs.measured.result == 'success'", forecast["if"])
        text = forecast["text"]
        nowcast = text[text.index("- name: Take the files from the nowcast job"):
                       text.index("- name: Take the files from the measured job")]
        measured = text[text.index("- name: Take the files from the measured job"):
                        text.index("- name: Render forecast frames")]
        self.assertIn("if: needs.nowcast.result == 'success'", nowcast)
        self.assertIn("name: public-after-nowcast", nowcast)
        self.assertIn("if: needs.nowcast.result != 'success'", measured)
        self.assertIn("name: public-after-measured", measured)

    def test_pages_never_deploys_the_nowcast_stage(self):
        deployed = re.findall(r"artifact_name: (\S+)", "\n".join(j["text"] for j in self.jobs.values()))
        self.assertEqual(sorted(deployed), ["pages-full", "pages-measured"])

    def test_the_full_pages_deploy_survives_a_failed_nowcast_job(self):
        full = self.jobs["deploy-full"]
        self.assertEqual(full["needs"], ["forecast", "deploy-measured"])
        self.assertIsNotNone(full["if"], "with no if, a failed nowcast job would skip this deploy")
        for part in ("!cancelled()", "needs.forecast.result == 'success'",
                     "needs.deploy-measured.result == 'success'", "needs.deploy-measured.result == 'failure'",
                     "needs.deploy-measured.result == 'skipped'", "needs.forecast.outputs.carry-lost != 'true'",
                     "needs.forecast.outputs.whole != 'false'"):
            self.assertIn(part, full["if"])

    def test_r2_gets_the_nowcast_between_the_measured_and_the_full_copies(self):
        r2 = self.jobs["r2-nowcast"]
        self.assertEqual(r2["needs"], ["nowcast", "r2-measured"])
        self.assertIn("!cancelled()", r2["if"])
        self.assertIn("needs.nowcast.result == 'success'", r2["if"])
        self.assertIn("name: pages-nowcast", r2["text"])
        self.assertIn("timeout-minutes: 4", r2["text"])
        self.assertIn("continue-on-error: true", r2["text"])
        self.assertEqual(self.jobs["r2-full"]["needs"], ["forecast", "r2-nowcast"])
        self.assertIn("!cancelled()", self.jobs["r2-full"]["if"])

    def test_every_r2_publish_leaves_the_regional_and_far_tiers_alone(self):
        # The far tier (D-447) is another workflow's, under its own prefix: all three main publishes must pass
        # it over, or each would hold it as a layer its site lacks and warn every tick (before B-346, delete it).
        for name in ("r2-measured", "r2-nowcast", "r2-full"):
            lines = [l.strip() for l in self.jobs[name]["text"].split("\n") if "publish_r2.py" in l and "run:" in l]
            self.assertEqual(lines, ["run: python publish_r2.py --dir site --ignore-prefix forecast-regional/ "
                                     "--ignore-prefix forecast-far/"], name)
            self.assertNotIn("--deadline", self.jobs[name]["text"], "the main publishes keep the 120-second deadline")

    def test_every_job_runs_on_the_pinned_image(self):
        for path in ("radar.yml", "forecast-regional.yml", "forecast-far.yml"):
            for name, job in jobs_of(os.path.join(".github", "workflows", path)).items():
                self.assertIn("runs-on: ubuntu-24.04", job["text"], f"{path} {name}")


# ---- A local replay of the workflow's logic (Actions cannot be run here) ----

STATUS_FUNCTIONS = ("success()", "failure()", "cancelled()", "always()")
TOKEN = re.compile(r"(&&|\|\||==|!=|!|\(|\)|'[^']*'|[A-Za-z_][A-Za-z0-9_.\-]*\(\)|[A-Za-z_][A-Za-z0-9_.\-]*)")


def evaluate(expr, values, status):
    """GitHub's `if:` on the values given (no YAML, no runner).

    `values` maps `needs.x.result`, `needs.x.outputs.y` and `steps.x.outputs.y` to strings, absent ones being '';
    `status` maps the four status functions to booleans. An `if:` naming no status function is GitHub's
    `success() && (...)`. Strings compare without case, as GitHub's do; `||` and `&&` hand back an operand.
    """
    expr = (expr or "").strip()
    if expr.startswith("${{") and expr.endswith("}}"):
        expr = expr[3:-2].strip()
    if not expr:
        expr = "success()"
    elif not any(f in expr for f in STATUS_FUNCTIONS):
        expr = f"success() && ({expr})"
    tokens, at = [], 0
    while at < len(expr):
        if expr[at].isspace():
            at += 1
            continue
        m = TOKEN.match(expr, at)
        if not m:
            raise ValueError(f"cannot read {expr[at:]!r}")
        tokens.append(m.group(1))
        at = m.end()
    py = []
    for t in tokens:
        if t == "&&":
            py.append(" and ")
        elif t == "||":
            py.append(" or ")
        elif t == "!":
            py.append(" not ")
        elif t in ("==", "!=", "(", ")"):
            py.append(f" {t} ")
        elif t.startswith("'"):
            py.append(repr(t[1:-1].lower()))
        elif t in STATUS_FUNCTIONS:
            py.append(repr(status[t]))
        else:
            py.append(repr(str(values.get(t, "")).lower()))
    try:
        return bool(eval("".join(py), {"__builtins__": {}}))
    except SyntaxError as err:
        raise ValueError(f"cannot read {expr!r}") from err


def replay(jobs, ends=None, outputs=None):
    """Every job's result when each job that runs ends as `ends` says (else success), with its `outputs`.

    A job's status functions look at every job before it, not only the ones it names (L-290).
    """
    ends, outputs = ends or {}, outputs or {}
    results = {}

    def before(name):
        seen, todo = set(), list(jobs[name]["needs"])
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo.extend(jobs[n]["needs"])
        return seen

    while len(results) < len(jobs):
        for name, job in jobs.items():
            if name in results or any(n not in results for n in job["needs"]):
                continue
            prior = [results[n] for n in before(name)]
            status = {"success()": all(r == "success" for r in prior), "failure()": any(r == "failure" for r in prior),
                      "cancelled()": False, "always()": True}
            values = {}
            for n in job["needs"]:
                values[f"needs.{n}.result"] = results[n]
                if results[n] != "skipped":
                    for k, v in outputs.get(n, {}).items():
                        values[f"needs.{n}.outputs.{k}"] = v
            results[name] = ends.get(name, "success") if evaluate(job["if"], values, status) else "skipped"
    return results


def steps_of(job_text):
    """A job's steps in order, each {"name", "id", "if", "text"}, read off the file's layout."""
    steps = []
    for line in job_text.split("\n"):
        m = re.match(r"^      - (name|uses): (.+)$", line)
        if m:
            steps.append({"name": m.group(2), "id": None, "if": None, "text": line})
            continue
        if not steps or not line.startswith("        "):
            continue
        steps[-1]["text"] += "\n" + line
        m = re.match(r"^        (id|if|name): (.+)$", line)
        if m:
            steps[-1][m.group(1)] = m.group(2)
    return steps


class WorkflowReplayTests(unittest.TestCase):
    """The job graph and the carry check replayed on the file's own conditions (B-330, B-331)."""

    def setUp(self):
        self.jobs = jobs_of(os.path.join(".github", "workflows", "radar.yml"))

    def test_the_evaluator_reads_github_as_github_does(self):
        on = {"success()": True, "failure()": False, "cancelled()": False, "always()": True}
        self.assertTrue(evaluate("${{ !cancelled() && needs.a.result == 'success' }}", {"needs.a.result": "success"}, on))
        self.assertFalse(evaluate("needs.a.result == 'success'", {"needs.a.result": "success"}, dict(on, **{"success()": False})),
                         "no status function: success() is implied")
        self.assertTrue(evaluate("steps.x.outputs.found == 'false'", {"steps.x.outputs.found": "FALSE"}, on),
                        "strings compare without case")
        self.assertFalse(evaluate("steps.x.outputs.found == 'false'", {}, on), "an output never written is ''")
        with self.assertRaises(ValueError):
            evaluate("needs.a.result === 1", {}, on)

    def test_every_job_runs_on_a_good_run(self):
        self.assertEqual(set(replay(self.jobs).values()), {"success"})

    def test_a_failed_measured_deploy_no_longer_costs_pages_the_full_site(self):
        got = replay(self.jobs, ends={"deploy-measured": "failure"})
        self.assertEqual(got["deploy-full"], "success", "B-330: the full site mends the failed measured deploy")
        self.assertEqual(got["r2-full"], "success")
        # The condition before B-330, replayed the same way, skipped it (run 40339049980).
        old = dict(self.jobs, **{"deploy-full": dict(self.jobs["deploy-full"], **{"if": (
            "${{ !cancelled() && needs.forecast.result == 'success' && needs.deploy-measured.result == 'success' }}")})})
        self.assertEqual(replay(old, ends={"deploy-measured": "failure"})["deploy-full"], "skipped")

    def test_a_cancelled_measured_deploy_still_skips_the_full_deploy(self):
        self.assertEqual(replay(self.jobs, ends={"deploy-measured": "cancelled"})["deploy-full"], "skipped")

    def test_a_lost_carry_keeps_the_new_forecast_off_pages_but_not_off_r2(self):
        got = replay(self.jobs, outputs={"forecast": {"carry-lost": "true"}})
        self.assertEqual(got["deploy-full"], "skipped")
        self.assertEqual(got["r2-full"], "success", "publish_r2.py guards R2 itself")
        self.assertEqual(replay(self.jobs, outputs={"forecast": {"carry-lost": ""}})["deploy-full"], "success")

    def test_a_failed_nowcast_job_still_publishes_the_forecast_everywhere(self):
        got = replay(self.jobs, ends={"nowcast": "failure"})
        self.assertEqual((got["forecast"], got["deploy-full"], got["r2-full"], got["r2-nowcast"]),
                         ("success", "success", "success", "skipped"))

    def test_a_failed_r2_copy_never_stops_the_next_one(self):
        got = replay(self.jobs, ends={"r2-measured": "failure", "r2-nowcast": "failure"})
        self.assertEqual((got["r2-nowcast"], got["r2-full"], got["deploy-full"]), ("failure", "success", "success"))

    def test_a_failed_forecast_job_publishes_no_full_site(self):
        got = replay(self.jobs, ends={"forecast": "failure"})
        self.assertEqual((got["deploy-full"], got["r2-full"]), ("skipped", "skipped"))

    def test_an_empty_restore_keeps_the_measured_site_off_pages_and_the_whole_full_site_mends_it(self):
        # B-346: the measured site lacks the forecast, cloud, wind and nowcast; the full site has them all.
        got = replay(self.jobs, outputs={"measured": {"whole": "false"}, "forecast": {"whole": "true"}})
        self.assertEqual(got["deploy-measured"], "skipped", "Pages keeps its last whole site")
        self.assertEqual((got["r2-measured"], got["nowcast"], got["forecast"]), ("success",) * 3)
        self.assertEqual((got["deploy-full"], got["r2-full"]), ("success", "success"))

    def test_a_full_site_still_lacking_a_layer_never_goes_to_pages(self):
        # B-346 with NOMADS down: no forecast drawn, so the full site lacks it too, run after run.
        got = replay(self.jobs, outputs={"measured": {"whole": "false"}, "forecast": {"whole": "false"}})
        self.assertEqual((got["deploy-measured"], got["deploy-full"]), ("skipped", "skipped"))
        self.assertEqual((got["r2-measured"], got["r2-nowcast"], got["r2-full"]), ("success",) * 3,
                         "publish_r2.py holds the layers it lacks")

    def test_a_site_check_that_broke_never_holds_pages_back(self):
        for broken in ("", "unknown"):
            got = replay(self.jobs, outputs={"measured": {"whole": broken}, "forecast": {"whole": broken}})
            self.assertEqual((got["deploy-measured"], got["deploy-full"]), ("success", "success"), repr(broken))

    def test_before_batch_13_an_empty_restore_reached_pages(self):
        # The conditions before B-346, replayed the same way: both deploys ran whatever the site lacked.
        old = dict(self.jobs, **{"deploy-measured": dict(self.jobs["deploy-measured"], **{"if": None})})
        got = replay(old, outputs={"measured": {"whole": "false"}})
        self.assertEqual(got["deploy-measured"], "success")

    def site_check_of(self, job):
        steps = steps_of(self.jobs[job]["text"])
        return steps, [s["name"] for s in steps]

    def test_each_pages_artifact_is_checked_first_and_the_check_never_fails_the_job(self):
        for job, publish in (("measured", "Publish the measured half"), ("forecast", "Publish everything")):
            steps, names = self.site_check_of(job)
            check = steps[names.index("Check the site is whole")]
            self.assertEqual(names.index("Check the site is whole") + 1, names.index(publish), job)
            self.assertEqual(check.get("id"), "whole", job)
            self.assertIn("continue-on-error: true", check["text"], job)
            self.assertIn("python -I -S site_check.py --dir public", check["text"], job)
            self.assertIn("whole: ${{ steps.whole.outputs.whole }}", self.jobs[job]["text"], job)
        self.assertEqual(self.jobs["deploy-measured"]["if"], "needs.measured.outputs.whole != 'false'")

    def test_an_empty_restore_is_said_in_the_runs_summary(self):
        steps, names = self.site_check_of("measured")
        restore = steps[names.index("Restore the published frames")]
        self.assertEqual(restore.get("id"), "restore")
        said = steps[names.index("Say so when the restore found nothing")]
        self.assertEqual(said["if"], "steps.restore.outputs.cache-matched-key == ''")
        self.assertIn("::warning::", said["text"])
        self.assertIn("B-346", said["text"])
        self.assertLess(names.index("Restore the published frames"), names.index("Say so when the restore found nothing"))

    def test_the_measured_job_runs_the_new_modules_tests(self):
        line = next(l for l in self.jobs["measured"]["text"].split("\n") if "python -m unittest" in l)
        for module in ("test_site_check", "test_canada", "test_lightning", "test_far", "test_far_gate"):
            self.assertIn(module, line.split())

    def test_a_failed_measured_job_publishes_nothing(self):
        got = replay(self.jobs, ends={"measured": "failure"})
        self.assertEqual({n for n, r in got.items() if r != "skipped"}, {"measured"})

    def carry_steps(self):
        steps = steps_of(self.jobs["forecast"]["text"])
        names = [s["name"] for s in steps]
        start = names.index("Carry the frames to the next run")
        return steps[start:names.index("Publish everything") + 1]

    def test_the_carry_is_checked_after_it_is_saved_and_before_anything_is_published(self):
        steps = self.carry_steps()
        self.assertEqual([s["name"] for s in steps],
                         ["Carry the frames to the next run", "Check the carry landed",
                          "Carry the frames again, the first carry not found", "Check the second carry landed",
                          "Keep a new forecast no carry holds off GitHub Pages", "Check the site is whole",
                          "Publish everything"])
        first, again = steps[1], steps[3]
        for step in (first, again):
            self.assertIn("continue-on-error: true", step["text"], "a broken check never holds the forecast back")
            self.assertIn("python -I -S carry_check.py", step["text"], "the token never meets a package's .pth")
        self.assertIn('--key "helmcast-radar-${{ github.run_id }}-${{ github.run_attempt }}-full"', first["text"])
        self.assertIn("key: helmcast-radar-${{ github.run_id }}-${{ github.run_attempt }}-full-again", steps[2]["text"])
        self.assertIn('--key "helmcast-radar-${{ github.run_id }}-${{ github.run_attempt }}-full-again"', again["text"])
        self.assertIn("carry-lost: ${{ steps.lost.outputs.lost }}", self.jobs["forecast"]["text"])
        self.assertIn('echo "lost=true" >> "$GITHUB_OUTPUT"', steps[4]["text"])

    def test_the_carry_check_replayed(self):
        steps = {s["name"]: s for s in self.carry_steps()}
        on = {"success()": True, "failure()": False, "cancelled()": False, "always()": True}

        def run(first, second, rendered):
            values = {"steps.forecast.outputs.rendered": rendered, "steps.carried.outputs.found": first}
            ran = {}
            for name in ("Carry the frames again, the first carry not found", "Check the second carry landed",
                         "Keep a new forecast no carry holds off GitHub Pages"):
                ran[name] = evaluate(steps[name]["if"], values, on)
                if name == "Check the second carry landed" and ran[name]:
                    values["steps.carried-again.outputs.found"] = second
            return tuple(ran.values())

        #                   first     second   drawn    -> saved again, checked again, kept off Pages
        self.assertEqual(run("true", None, "true"), (False, False, False))
        self.assertEqual(run("false", "true", "true"), (True, True, False))
        self.assertEqual(run("false", "false", "true"), (True, True, True))
        self.assertEqual(run("false", "false", "false"), (True, True, False), "no new forecast: nothing to keep off")
        self.assertEqual(run("false", "unknown", "true"), (True, True, False), "unknown counts as landed")
        self.assertEqual(run("unknown", None, "true"), (False, False, False))
        self.assertEqual(run("", None, "true"), (False, False, False), "a check that crashed wrote nothing")


class FarDispatchTests(unittest.TestCase):
    """radar.yml's forecast job starts the far tier by a check on every tick (SeaWise D-447, plan section 3.3)."""

    def setUp(self):
        self.steps = steps_of(jobs_of(os.path.join(".github", "workflows", "radar.yml"))["forecast"]["text"])
        self.names = [s["name"] for s in self.steps]
        self.check = self.steps[self.names.index("Ask whether the far tier needs drawing")]
        self.start = self.steps[self.names.index("Start the far tier's workflow for the near tier's run")]

    def test_the_check_runs_every_tick_after_the_near_render_and_before_the_prune(self):
        self.assertIsNone(self.check["if"], "every tick: f15 usually lands after the near render's own tick")
        self.assertLess(self.names.index("Render cloud cover with the forecast"),
                        self.names.index("Ask whether the far tier needs drawing"))
        self.assertEqual(self.names.index("Ask whether the far tier needs drawing") + 1,
                         self.names.index("Start the far tier's workflow for the near tier's run"))
        self.assertLess(self.names.index("Start the far tier's workflow for the near tier's run"),
                        self.names.index("Prune forecast frames the timeline can no longer reach, an hour after "
                                         "they are replaced"))
        self.assertIn("run: python far_gate.py --near-manifest public/manifest.json", self.check["text"])
        self.assertEqual(self.check["id"], "far")

    def test_a_failed_or_slow_check_never_holds_the_job_or_the_measured_radar_back(self):
        for step in (self.check, self.start):
            self.assertIn("continue-on-error: true", step["text"], step["name"])
            self.assertIn("timeout-minutes: 2", step["text"], step["name"])

    def test_only_the_dispatch_holds_the_token_and_it_runs_no_python(self):
        self.assertNotIn("GH_TOKEN", self.check["text"])
        self.assertIn("GH_TOKEN: ${{ github.token }}", self.start["text"])
        self.assertNotIn("python", self.start["text"])
        self.assertEqual(self.start["if"], "steps.far.outputs.draw == 'true'")
        self.assertIn('run: gh workflow run forecast-far.yml --ref "$REF" -f run="$RUN"', self.start["text"])
        self.assertIn("RUN: ${{ steps.far.outputs.run }}", self.start["text"],
                      "the run reaches the shell through the environment, never pasted into the command")
        self.assertIn("REF: ${{ github.ref_name }}", self.start["text"], "and the branch name too")

    def test_both_dispatches_take_the_branch_through_the_environment(self):
        # No value of GitHub's pasted into a dispatch's shell line (the re-check reader's note 5).
        regional = self.steps[self.names.index("Start the regional tier's workflow for the same run")]
        for step in (regional, self.start):
            run = next(l for l in step["text"].split("\n") if l.strip().startswith("run:"))
            self.assertNotIn("${{", run, step["name"])
            self.assertIn('--ref "$REF"', run, step["name"])
            self.assertIn("REF: ${{ github.ref_name }}", step["text"], step["name"])

    def test_the_dispatch_replayed(self):
        on = {"success()": True, "failure()": False, "cancelled()": False, "always()": True}
        for draw, started in (("true", True), ("false", False), ("", False), ("TRUE", True)):
            self.assertEqual(evaluate(self.start["if"], {"steps.far.outputs.draw": draw}, on), started, draw)


class FarWorkflowTests(unittest.TestCase):
    """forecast-far.yml: the far tier's own workflow (SeaWise D-447, plan sections 3.2 to 3.5)."""

    PATH = os.path.join(".github", "workflows", "forecast-far.yml")
    RENDERS = ("Render the far radar, close cells and national frame",
               "Render the far radar's regional pictures from the same downloads",
               "Render far wind, hours 7 to 15", "Render far cloud, hours 7 to 15")

    def setUp(self):
        with open(os.path.join(HERE, self.PATH)) as f:
            self.text = f.read()
        self.jobs = jobs_of(self.PATH)
        self.steps = steps_of(self.jobs["far"]["text"])
        self.names = [s["name"] for s in self.steps]

    def step(self, name):
        return self.steps[self.names.index(name)]

    def test_it_is_dispatched_only_with_its_own_group_never_the_measured_radars(self):
        self.assertIn("on:\n  workflow_dispatch:\n", self.text)
        self.assertNotIn("schedule:", self.text)
        self.assertIn("concurrency:\n  group: seawise-radar-forecast-far\n  cancel-in-progress: false\n", self.text)
        self.assertNotIn("helmcast-radar", self.text)

    def test_one_job_on_the_pinned_image_inside_25_minutes_holding_read_only(self):
        self.assertEqual(list(self.jobs), ["far"])
        self.assertIn("timeout-minutes: 25", self.jobs["far"]["text"])
        self.assertIn("\npermissions:\n  contents: read\n\n", self.text)
        for forbidden in ("actions: write", "pages: write", "id-token", "contents: write", "GH_TOKEN",
                          "github.token", "actions/cache", "upload-pages-artifact"):
            self.assertNotIn(forbidden, self.text, forbidden)
        self.assertIn("persist-credentials: false", self.step("actions/checkout@v4")["text"])

    def test_it_asks_again_before_anything_is_drawn_and_draws_only_on_yes(self):
        check = self.step("Ask again whether the far tier needs drawing")
        self.assertEqual(check["id"], "check")
        self.assertIsNone(check["if"])
        self.assertNotIn("continue-on-error", check["text"], "a broken check is red, and draws nothing")
        self.assertIn('run: python far_gate.py --run="$RUN"', check["text"],
                      "one argument, even for a value starting with --; blank: R2's near run (far_gate's default)")
        self.assertIn("RUN: ${{ inputs.run }}", check["text"])
        after = self.names[self.names.index("Ask again whether the far tier needs drawing") + 1:]
        self.assertEqual(after, list(self.RENDERS) + [
            "Prune pictures the timeline can no longer reach, an hour after they are replaced",
            "Publish the far tier to R2 under its own prefix"])
        for name in after:
            self.assertEqual(self.step(name)["if"], "steps.check.outputs.draw == 'true'", name)

    def test_no_value_from_outside_is_pasted_into_a_command(self):
        for line in self.text.split("\n"):
            if line.strip().startswith("run:") or line.startswith("          python"):
                self.assertNotIn("${{", line, line)

    def test_every_product_draws_the_checked_run_through_one_local_copy(self):
        for name in self.RENDERS:
            text = self.step(name)["text"]
            self.assertIn("HRRR_RUN: ${{ steps.check.outputs.run }}", text, name)
            self.assertIn("HRRR_CACHE_DIR: ${{ runner.temp }}/hrrr", text, name)
            self.assertIn("--leads far", text, name)
        self.assertIn("run: python render.py --leads far --out site/forecast-far",
                      self.step(self.RENDERS[0])["text"])
        self.assertIn("run: python render.py --leads far --regional --out site/forecast-far/regional",
                      self.step(self.RENDERS[1])["text"])
        self.assertIn("run: python wind.py --leads far --out site/forecast-far/wind", self.step(self.RENDERS[2])["text"])
        self.assertIn("run: python cloud.py --leads far --out site/forecast-far/cloud",
                      self.step(self.RENDERS[3])["text"])

    def test_the_close_set_is_required_and_the_other_layers_are_not(self):
        self.assertNotIn("continue-on-error", self.step(self.RENDERS[0])["text"],
                         "no close set, no far manifest: nothing published, the next tick tries again")
        for name in self.RENDERS[1:]:
            self.assertIn("continue-on-error: true", self.step(name)["text"], name)

    def test_it_publishes_under_its_prefix_and_only_that_step_holds_the_keys(self):
        publish = self.step("Publish the far tier to R2 under its own prefix")
        self.assertIn("run: python publish_r2.py --dir site/forecast-far --prefix forecast-far/ --deadline 600\n",
                      publish["text"] + "\n", "nothing waits on this group; each run puts its whole set (reader S3)")
        self.assertEqual(self.text.count("secrets."), 3)
        for key in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
            self.assertIn(f"{key}: ${{{{ secrets.{key} }}}}", publish["text"])

    def test_it_prunes_all_four_layers_from_replacement(self):
        prune = self.step("Prune pictures the timeline can no longer reach, an hour after they are replaced")["text"]
        for d in ("site/forecast-far", "site/forecast-far/regional", "site/forecast-far/wind",
                  "site/forecast-far/cloud"):
            self.assertIn(f"python prune.py --dir {d} --keep-newer-than 135 --from-replacement\n", prune + "\n", d)

    def test_its_tests_run_before_it_draws(self):
        line = next(l for l in self.jobs["far"]["text"].split("\n") if "python -m unittest" in l)
        for module in ("test_far", "test_far_gate", "test_render", "test_prune", "test_publish_r2", "test_r2_listing"):
            self.assertIn(module, line.split())
        self.assertLess(self.names.index("Unit tests for the renderer maths, the gates and the publisher"),
                        self.names.index("Ask again whether the far tier needs drawing"))


class KeepRuleTests(unittest.TestCase):
    """publish_r2.KEEP_RULES is the prune's keep rule as the workflows run it (B-331): one fact, pinned in both places."""

    PRUNE = re.compile(r"python prune\.py --dir (\S+) --keep-newer-than (\d+)((?: --[a-z-]+)*)")

    def test_every_prune_line_matches_the_publishers_table(self):
        import publish_r2
        found = {}
        for path, root in ((os.path.join(".github", "workflows", "radar.yml"), "public"),
                           (os.path.join(".github", "workflows", "forecast-regional.yml"), "site"),
                           (os.path.join(".github", "workflows", "forecast-far.yml"), "site")):
            with open(os.path.join(HERE, path)) as f:
                for d, minutes, flags in self.PRUNE.findall(f.read()):
                    self.assertTrue(d == root or d.startswith(root + "/"), d)
                    key = d[len(root) + 1:] + "/" if d != root else ""
                    found[key] = (int(minutes), "--from-replacement" in flags, "--unstamped-as-old-as-stamped" in flags)
        self.assertEqual(found, publish_r2.KEEP_RULES)


if __name__ == "__main__":
    unittest.main()
