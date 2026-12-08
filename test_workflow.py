"""The radar's workflows, pinned: radar.yml (the measured radar) and forecast.yml (the near forecast) since B-413's
fix (SeaWise D-451: GitHub Pages retired), and the regional and far tiers'. Pure; no network, no YAML library.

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


RADAR = os.path.join(".github", "workflows", "radar.yml")
FORECAST = os.path.join(".github", "workflows", "forecast.yml")
REGIONAL = os.path.join(".github", "workflows", "forecast-regional.yml")
FAR = os.path.join(".github", "workflows", "forecast-far.yml")
WORKFLOWS = (RADAR, FORECAST, REGIONAL, FAR)
ON = {"success()": True, "failure()": False, "cancelled()": False, "always()": True}

# The forecast's steps, which lived in radar.yml's forecast job until B-413's fix and live in forecast.yml's now.
FORECAST_STEPS = (
    "Render forecast frames when NOMADS has a newer run",
    "Start the regional tier's workflow for the same run",
    "Render wind vectors with the forecast",
    "Render cloud cover with the forecast",
    "Ask whether the far tier needs drawing",
    "Start the far tier's workflow for the near tier's run",
    "Prune forecast frames the timeline can no longer reach, an hour after they are replaced",
    "Carry the forecast to the next run",
    "Check the carry landed",
    "Carry the forecast again, the first carry not found",
    "Check the second carry landed",
    "Say so when no carry holds the new forecast",
)

# The actions as GitHub's Node.js 20 notice named them, each moved to the major that runs on Node.js 24 (its
# action.yml's `runs.using` read at the release, 2026-12-08). Any other `uses:` is a change to make on purpose.
NODE24 = {"actions/checkout@v7", "actions/setup-python@v7", "actions/cache/restore@v6", "actions/cache/save@v6",
          "actions/upload-artifact@v7", "actions/download-artifact@v8"}


def text_of(path):
    with open(os.path.join(HERE, path)) as f:
        return f.read()


def code(text):
    """The lines that are not comments: what GitHub runs, not what the notes say."""
    return "\n".join(l for l in text.split("\n") if not l.strip().startswith("#"))


def run_lines(text):
    return [l.strip()[len("run: "):] for l in text.split("\n") if l.strip().startswith("run: ")]


def concurrency_of(path):
    m = re.search(r"^concurrency:\n  group: (\S+)\n  cancel-in-progress: (\S+)\n", text_of(path), re.M)
    return m and (m.group(1), m.group(2))


def cache_steps(path):
    """Every actions/cache step of every job: {"job", "name", "kind", "key", "restore_keys"}, read from the step's own
    text in any order of its keys."""
    found = []
    for job, spec in jobs_of(path).items():
        for step in steps_of(spec["text"]):
            m = re.search(r"uses: actions/cache/(restore|save)@", step["text"])
            if not m:
                continue
            lines = step["text"].split("\n")
            key = next((l.split("key: ", 1)[1].strip() for l in lines if l.strip().startswith("key: ")), None)
            restore_keys = []
            for i, l in enumerate(lines):
                if l.strip().startswith("restore-keys:"):
                    value = l.split("restore-keys:", 1)[1].strip()
                    if value == "|":
                        indent = len(l) - len(l.lstrip())
                        for more in lines[i + 1:]:
                            if not more.strip() or len(more) - len(more.lstrip()) <= indent:
                                break
                            restore_keys.append(more.strip())
                    elif value:
                        restore_keys.append(value)
            found.append({"job": job, "name": step["name"], "kind": m.group(1), "key": key,
                          "restore_keys": restore_keys})
    return found


class MeasuredWorkflowTests(unittest.TestCase):
    """radar.yml keeps the measured frames, lightning, the nowcast and their R2 copies, and starts forecast.yml."""

    def setUp(self):
        self.text = text_of(RADAR)
        self.jobs = jobs_of(RADAR)

    def steps(self, job):
        return steps_of(self.jobs[job]["text"])

    def test_its_jobs_are_the_measured_halfs_and_the_forecasts_start(self):
        self.assertEqual(list(self.jobs), ["start-forecast", "measured", "nowcast", "r2-measured", "r2-nowcast"])

    def test_it_keeps_its_own_group_and_holds_no_write_token_at_the_top(self):
        self.assertEqual(concurrency_of(RADAR), ("helmcast-radar", "false"))
        self.assertIn("\npermissions:\n  contents: read\n\n", self.text)

    def test_no_forecast_step_is_left_here(self):
        names = [s["name"] for job in self.jobs for s in self.steps(job)]
        for name in FORECAST_STEPS:
            self.assertNotIn(name, names)
        runs = " ".join(run_lines(code(self.text)))
        for script in ("render.py", " gate.py", "wind.py", "cloud.py", "far_gate.py", "carry_check.py",
                       "forecast-regional.yml", "forecast-far.yml", "--layers forecast", "--keep forecast"):
            self.assertNotIn(script, runs, script)

    def test_the_forecast_is_started_at_the_top_of_every_tick_by_a_job_that_can_do_nothing_else(self):
        start = self.jobs["start-forecast"]
        self.assertEqual(start["needs"], [])
        self.assertIsNone(start["if"], "every tick")
        self.assertIn("continue-on-error: true", start["text"])
        self.assertIn("timeout-minutes: 2", start["text"])
        self.assertIn("    permissions:\n      contents: read\n      actions: write\n    steps:", start["text"],
                      "the forecast job's own dispatch pair, and no more")
        steps = self.steps("start-forecast")
        self.assertEqual([s["name"] for s in steps], ["Start the forecast's workflow"])
        self.assertEqual(run_lines(steps[0]["text"]), ['gh workflow run forecast.yml --ref "$REF"'])
        for line in ("GH_TOKEN: ${{ github.token }}", "GH_REPO: ${{ github.repository }}",
                     "REF: ${{ github.ref_name }}"):
            self.assertIn(line, steps[0]["text"])
        self.assertNotIn("checkout", start["text"])
        self.assertNotIn("python", code(start["text"]))
        for job in ("measured", "nowcast", "r2-measured", "r2-nowcast"):
            self.assertNotIn("actions: write", self.jobs[job]["text"], job)
            self.assertNotIn("GH_TOKEN", self.jobs[job]["text"], job)

    def test_the_measured_job_keeps_only_its_layers_of_what_it_restored_before_it_draws(self):
        names = [s["name"] for s in self.steps("measured")]
        order = ["Restore the published frames", "Say so when the restore found nothing",
                 "Keep only the measured radar's layers", "Unit tests for the renderer maths", "Render measured frames",
                 "Render observed lightning", "Prune measured frames the timeline can no longer reach, an hour after",
                 "Carry the frames to the next run (measured)", "Hand the files to the nowcast job and the R2 copies"]
        self.assertEqual([n for n in names if n in order], order)
        keep = self.steps("measured")[names.index("Keep only the measured radar's layers")]
        self.assertEqual(run_lines(keep["text"]), ["python -I -S layers.py --dir public --keep measured"])
        self.assertIn("continue-on-error: true", keep["text"], "a broken tidy never stops the measured radar")

    def test_the_measured_cache_is_its_own_family_falling_back_only_to_the_one_workflows_carries(self):
        measured = self.jobs["measured"]["text"]
        self.assertIn("key: helmcast-measured-${{ github.run_id }}-${{ github.run_attempt }}\n", measured)
        self.assertIn("restore-keys: |\n            helmcast-measured-\n            helmcast-radar-\n", measured,
                      "its own carries first; the one workflow's only when it has none")
        self.assertIn("key: helmcast-measured-${{ github.run_id }}-${{ github.run_attempt }}-measured\n", measured)
        self.assertIn("key: helmcast-measured-${{ github.run_id }}-${{ github.run_attempt }}-nowcast\n",
                      self.jobs["nowcast"]["text"])

    def test_the_measured_tests_are_the_measured_code_and_never_the_forecasts_alone(self):
        line = next(l for l in self.jobs["measured"]["text"].split("\n") if "python -m unittest" in l).split()
        for module in ("test_cells", "test_nowcast", "test_render", "test_steps", "test_prune",
                       "test_coverage_mask", "test_canada", "test_lightning", "test_layers"):
            self.assertIn(module, line)
        for module in ("test_gate", "test_far", "test_far_gate", "test_carry_check", "test_site_check", "test_workflow"):
            self.assertNotIn(module, line, "a failing test of the forecast's own code, or of the workflow files, "
                                           "never stops this job")

    def test_the_measured_half_publishes_without_waiting_for_the_nowcast(self):
        measured = self.jobs["measured"]
        self.assertNotIn("nowcast.py", code(measured["text"]))
        self.assertIn("python prune.py --dir public/observed --keep-newer-than 180", measured["text"])
        self.assertEqual(measured["needs"], [])
        self.assertEqual(self.jobs["r2-measured"]["needs"], ["measured"])

    def test_the_nowcast_job_draws_from_the_measured_files_and_prunes_after(self):
        nowcast = self.jobs["nowcast"]
        self.assertEqual(nowcast["needs"], ["measured"])
        order = ["Take the files from the measured job", "Render the nowcast from the last two measured frames",
                 "Prune projected frames the timeline can no longer reach, an hour after",
                 "Carry the frames to the next run (nowcast)", "Hand the files to the R2 copy"]
        self.assertEqual([s for s in nowcast["steps"] if s in order], order)
        self.assertIn("name: public-after-measured", nowcast["text"])
        self.assertIn("python nowcast.py --out public/nowcast", nowcast["text"])
        self.assertIn("python prune.py --dir public/nowcast --keep-newer-than 70", nowcast["text"])
        self.assertIn("name: public-after-nowcast", nowcast["text"])
        render = nowcast["text"][nowcast["text"].index("- name: Render the nowcast"):
                                 nowcast["text"].index("- name: Prune projected")]
        self.assertIn("continue-on-error: true", render)
        self.assertIn("permissions:\n      contents: read", nowcast["text"])

    def test_both_r2_copies_publish_only_the_measured_layers_from_the_files_handed_on(self):
        for name, artifacts in (("r2-measured", ["public-after-measured"]),
                                ("r2-nowcast", ["public-after-nowcast", "public-after-measured"])):
            job = self.jobs[name]
            self.assertEqual([l for l in run_lines(job["text"]) if "publish_r2.py" in l],
                             ["python publish_r2.py --dir site --layers measured"], name)
            self.assertEqual(re.findall(r"name: (public-after-\S+)\n          path: site", job["text"]), artifacts, name)
            self.assertIn("timeout-minutes: 4", job["text"], name)
            self.assertIn("continue-on-error: true", job["text"], name)
            self.assertIn("permissions:\n      contents: read\n", job["text"], name)
            self.assertNotIn("--deadline", job["text"], "the measured publishes keep the 120-second deadline")
        self.assertIn("python -m unittest test_publish_r2 test_layers", self.jobs["r2-measured"]["text"])

    def test_the_nowcast_copy_is_a_second_chance_for_the_measured_frames_when_the_nowcast_failed(self):
        r2 = self.jobs["r2-nowcast"]
        self.assertEqual(r2["needs"], ["measured", "nowcast", "r2-measured"])
        self.assertEqual(r2["if"], "${{ !cancelled() && needs.measured.result == 'success' }}")
        steps = {s["name"]: s for s in steps_of(r2["text"])}
        with_nowcast = steps["Take the measured half and the nowcast"]
        without = steps["Take the measured half, the nowcast job having failed"]
        for result, nowcast_files, measured_files in (("success", True, False), ("failure", False, True),
                                                      ("skipped", False, True)):
            values = {"needs.nowcast.result": result}
            self.assertEqual(evaluate(with_nowcast["if"], values, ON), nowcast_files, result)
            self.assertEqual(evaluate(without["if"], values, ON), measured_files, result)


class ForecastWorkflowTests(unittest.TestCase):
    """forecast.yml: the near forecast in a workflow of its own (SeaWise B-413's fix, D-451)."""

    def setUp(self):
        self.text = text_of(FORECAST)
        self.jobs = jobs_of(FORECAST)
        self.steps = steps_of(self.jobs["forecast"]["text"])
        self.names = [s["name"] for s in self.steps]

    def step(self, name):
        return self.steps[self.names.index(name)]

    def test_it_is_started_only_by_dispatch_in_its_own_group(self):
        self.assertIn("\non:\n  workflow_dispatch:\n\nconcurrency:", self.text)
        self.assertNotIn("schedule:", self.text)
        self.assertEqual(concurrency_of(FORECAST), ("seawise-radar-forecast", "false"))
        self.assertEqual(list(self.jobs), ["forecast", "r2-forecast"])

    def test_every_forecast_step_is_here_in_the_order_it_ran_in_radar_yml(self):
        self.assertEqual([n for n in self.names if n in FORECAST_STEPS], list(FORECAST_STEPS))
        order = ["Unit tests for the renderer maths and the gates", "Restore the published forecast",
                 "Say so when the restore found nothing", "Keep only the forecast's layers",
                 "Render forecast frames when NOMADS has a newer run"]
        self.assertEqual([n for n in self.names if n in order], order)
        self.assertEqual(self.names[-1], "Hand the forecast to the R2 copy")

    def test_its_tests_are_the_forecasts_code(self):
        line = next(l for l in self.jobs["forecast"]["text"].split("\n") if "python -m unittest" in l).split()
        for module in ("test_cells", "test_render", "test_gate", "test_far", "test_far_gate", "test_prune",
                       "test_carry_check", "test_layers", "test_workflow"):
            self.assertIn(module, line)

    def test_its_cache_is_its_own_family_falling_back_once_to_the_one_workflows_carry(self):
        restore = self.step("Restore the published forecast")["text"]
        self.assertIn("key: helmcast-forecast-${{ github.run_id }}-${{ github.run_attempt }}\n", restore)
        self.assertIn("restore-keys: |\n            helmcast-forecast-\n            helmcast-radar-\n", restore + "\n",
                      "its own carries first; the one workflow's last carry only when it has none")
        keep = self.step("Keep only the forecast's layers")
        self.assertEqual(run_lines(keep["text"]), ["python -I -S layers.py --dir public --keep forecast"])
        self.assertIn("continue-on-error: true", keep["text"])
        self.assertLess(self.names.index("Restore the published forecast"),
                        self.names.index("Keep only the forecast's layers"))

    def test_the_carry_is_checked_after_it_is_saved_under_this_families_keys(self):
        steps = self.steps[self.names.index("Carry the forecast to the next run"):
                           self.names.index("Hand the forecast to the R2 copy")]
        self.assertEqual([s["name"] for s in steps], list(FORECAST_STEPS[7:]))
        key = "helmcast-forecast-${{ github.run_id }}-${{ github.run_attempt }}"
        self.assertIn(f"key: {key}\n", steps[0]["text"] + "\n")
        self.assertIn(f'--key "{key}"', steps[1]["text"])
        self.assertIn(f"key: {key}-again\n", steps[2]["text"] + "\n")
        self.assertIn(f'--key "{key}-again"', steps[3]["text"])
        for step in (steps[1], steps[3]):
            self.assertIn("continue-on-error: true", step["text"], "a broken check never holds the forecast back")
            self.assertIn("python -I -S carry_check.py", step["text"], "the token never meets a package's .pth")
        self.assertIn("::warning::", steps[4]["text"])
        self.assertNotIn("GITHUB_OUTPUT", steps[4]["text"], "nothing reads it since Pages went (D-451)")

    def test_the_carry_check_replayed(self):
        steps = {s["name"]: s for s in self.steps}

        def run(first, second, rendered):
            values = {"steps.forecast.outputs.rendered": rendered, "steps.carried.outputs.found": first}
            ran = {}
            for name in ("Carry the forecast again, the first carry not found", "Check the second carry landed",
                         "Say so when no carry holds the new forecast"):
                ran[name] = evaluate(steps[name]["if"], values, ON)
                if name == "Check the second carry landed" and ran[name]:
                    values["steps.carried-again.outputs.found"] = second
            return tuple(ran.values())

        #                   first     second   drawn    -> saved again, checked again, said
        self.assertEqual(run("true", None, "true"), (False, False, False))
        self.assertEqual(run("false", "true", "true"), (True, True, False))
        self.assertEqual(run("false", "false", "true"), (True, True, True))
        self.assertEqual(run("false", "false", "false"), (True, True, False), "no new forecast: nothing to say")
        self.assertEqual(run("false", "unknown", "true"), (True, True, False), "unknown counts as landed")
        self.assertEqual(run("unknown", None, "true"), (False, False, False))
        self.assertEqual(run("", None, "true"), (False, False, False), "a check that crashed wrote nothing")

    def test_the_forecast_job_holds_the_dispatch_token_away_from_the_renderer(self):
        job = self.jobs["forecast"]["text"]
        self.assertIn("    permissions:\n      contents: read\n      actions: write\n", job)
        self.assertIn("persist-credentials: false", self.step("actions/checkout@v7")["text"])
        for step in self.steps:
            if "GH_TOKEN" in step["text"]:
                self.assertIn(step["name"], ("Start the regional tier's workflow for the same run",
                                             "Start the far tier's workflow for the near tier's run",
                                             "Check the carry landed", "Check the second carry landed"))
        self.assertNotIn("secrets.", job, "the write keys are r2-forecast's alone")

    def test_its_r2_copy_publishes_only_the_forecasts_layers(self):
        r2 = self.jobs["r2-forecast"]
        self.assertEqual(r2["needs"], ["forecast"])
        self.assertEqual(r2["if"], "${{ !cancelled() && needs.forecast.result == 'success' }}")
        self.assertEqual([l for l in run_lines(r2["text"]) if "publish_r2.py" in l],
                         ["python publish_r2.py --dir site --layers forecast"])
        self.assertIn("name: forecast-site\n          path: site", r2["text"])
        self.assertIn("name: forecast-site\n          path: public", self.jobs["forecast"]["text"])
        self.assertIn("timeout-minutes: 4", r2["text"])
        self.assertIn("continue-on-error: true", r2["text"])
        self.assertIn("    permissions:\n      contents: read\n    steps:", r2["text"])
        self.assertEqual(self.text.count("secrets."), 3)
        publish = steps_of(r2["text"])[-1]
        for key in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
            self.assertIn(f"{key}: ${{{{ secrets.{key} }}}}", publish["text"])
        self.assertNotIn("--deadline", r2["text"], "the forecast publish keeps the 120-second deadline")

    def test_the_forecast_job_takes_its_files_from_its_own_carry_never_from_the_measured_run(self):
        job = code(self.jobs["forecast"]["text"])
        self.assertNotIn("download-artifact", job)
        self.assertNotIn("public-after-", self.text)

    def test_a_failed_forecast_job_publishes_nothing(self):
        self.assertEqual(replay(self.jobs, ends={"forecast": "failure"})["r2-forecast"], "skipped")
        self.assertEqual(replay(self.jobs)["r2-forecast"], "success")


class FarDispatchTests(unittest.TestCase):
    """forecast.yml's forecast job starts the far tier by a check on every tick (SeaWise D-447, plan section 3.3)."""

    def setUp(self):
        self.steps = steps_of(jobs_of(FORECAST)["forecast"]["text"])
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

    def test_a_failed_or_slow_check_never_holds_the_job_back(self):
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

    def test_every_dispatch_takes_the_branch_and_the_repository_through_the_environment(self):
        # No value of GitHub's pasted into a dispatch's shell line (the re-check reader's note 5); the repository named
        # outright, so no dispatch leans on a checkout's git remote (the B-413 build reader's note 3).
        regional = self.steps[self.names.index("Start the regional tier's workflow for the same run")]
        start_forecast = steps_of(jobs_of(RADAR)["start-forecast"]["text"])[0]
        for step in (regional, self.start, start_forecast):
            run = next(l for l in step["text"].split("\n") if l.strip().startswith("run:"))
            self.assertNotIn("${{", run, step["name"])
            self.assertIn('--ref "$REF"', run, step["name"])
            self.assertIn("REF: ${{ github.ref_name }}", step["text"], step["name"])
            self.assertIn("GH_REPO: ${{ github.repository }}", step["text"], step["name"])

    def test_the_dispatch_replayed(self):
        for draw, started in (("true", True), ("false", False), ("", False), ("TRUE", True)):
            self.assertEqual(evaluate(self.start["if"], {"steps.far.outputs.draw": draw}, ON), started, draw)


class TwoWorkflowsTests(unittest.TestCase):
    """What holds across the four workflows since B-413's fix and D-451."""

    def test_each_workflow_has_a_group_of_its_own(self):
        groups = {path: concurrency_of(path) for path in WORKFLOWS}
        self.assertEqual(groups, {RADAR: ("helmcast-radar", "false"),
                                  FORECAST: ("seawise-radar-forecast", "false"),
                                  REGIONAL: ("seawise-radar-forecast-regional", "false"),
                                  FAR: ("seawise-radar-forecast-far", "false")})

    def test_no_cache_family_restores_anothers_carry_and_the_old_family_is_only_read(self):
        # Every cache step of every job, its key and restore-keys read from its own text in any order (the re-check
        # reader's note 1: a regex over the file missed a step written key-before-path, and all but one restore).
        steps = {path: cache_steps(path) for path in WORKFLOWS}
        restores = {path: [s for s in found if s["kind"] == "restore"] for path, found in steps.items()}
        saves = {path: [s["key"] for s in found if s["kind"] == "save"] for path, found in steps.items()}
        for path, own in ((RADAR, ["helmcast-measured-", "helmcast-radar-"]),
                          (FORECAST, ["helmcast-forecast-", "helmcast-radar-"])):
            self.assertTrue(restores[path], path)
            for step in restores[path]:
                self.assertEqual(step["restore_keys"], own, f"{path} {step['job']}: its own carries first, then the "
                                                            "one workflow's from before the split")
        for path, keys in saves.items():
            for key in keys:
                firsts = [other for other, found in restores.items() for step in found
                          if step["restore_keys"] and key.startswith(step["restore_keys"][0])]
                self.assertEqual(set(firsts), {path}, f"{path} saves {key}")
                # Nothing saves under the one workflow's old prefix any more, so both fallbacks end once its carries
                # are evicted, and "the restore found nothing" can fire again (the build reader's S1).
                self.assertFalse(key.startswith("helmcast-radar-"), f"{path} saves {key}")
                for other, found in restores.items():
                    if other != path:
                        for step in found:
                            for prefix in step["restore_keys"]:
                                self.assertFalse(key.startswith(prefix), f"{other} could restore {path}'s {key}")
        for path in WORKFLOWS:
            self.assertIsNone(re.search(r"^\s*key: helmcast-radar-", text_of(path), re.M), path)
        self.assertEqual(len(saves[RADAR]), 2)
        self.assertEqual(len(saves[FORECAST]), 2)

    def test_every_action_is_on_node_24(self):
        for path in WORKFLOWS:
            for used in re.findall(r"uses: (\S+)", text_of(path)):
                self.assertIn(used, NODE24, f"{path}: {used}")

    def test_github_pages_is_gone_from_every_workflow(self):
        for path in WORKFLOWS:
            text = code(text_of(path))
            for gone in ("pages: write", "id-token", "environment:", "deploy-pages", "upload-pages-artifact",
                         "github-pages", "name: pages-"):
                self.assertNotIn(gone, text, f"{path}: {gone}")

    def test_each_main_publish_and_tidy_names_its_own_workflows_layers(self):
        for path, owner in ((RADAR, "measured"), (FORECAST, "forecast")):
            runs = run_lines(text_of(path))
            publishes = [r for r in runs if "publish_r2.py" in r]
            self.assertTrue(publishes, path)
            for r in publishes:
                self.assertTrue(r.endswith(f"--layers {owner}"), r)
                self.assertNotIn("--prefix", r)
                self.assertNotIn("--ignore-prefix", r)
            self.assertIn(f"python -I -S layers.py --dir public --keep {owner}", runs)
        for path in (REGIONAL, FAR):
            for r in (r for r in run_lines(text_of(path)) if "publish_r2.py" in r):
                self.assertIn("--prefix forecast-", r)
                self.assertNotIn("--layers", r)

    def test_every_artifact_a_job_takes_was_handed_on_by_a_job_it_needs(self):
        for path in (RADAR, FORECAST):
            jobs = jobs_of(path)

            def before(name):
                seen, todo = set(), list(jobs[name]["needs"])
                while todo:
                    n = todo.pop()
                    if n not in seen:
                        seen.add(n)
                        todo.extend(jobs[n]["needs"])
                return seen

            uploads = {}
            for name, job in jobs.items():
                for artifact in re.findall(r"upload-artifact@\S+\n        with:\n          name: (\S+)", job["text"]):
                    uploads[artifact] = name
            for name, job in jobs.items():
                for artifact in re.findall(r"download-artifact@\S+\n        with:\n          name: (\S+)", job["text"]):
                    self.assertIn(uploads.get(artifact), before(name), f"{path} {name} takes {artifact}")

    def test_every_job_runs_on_the_pinned_image(self):
        for path in WORKFLOWS:
            for name, job in jobs_of(path).items():
                self.assertIn("runs-on: ubuntu-24.04", job["text"], f"{path} {name}")


class WorkflowReplayTests(unittest.TestCase):
    """radar.yml's job graph replayed on the file's own conditions."""

    def setUp(self):
        self.jobs = jobs_of(RADAR)

    def test_the_evaluator_reads_github_as_github_does(self):
        self.assertTrue(evaluate("${{ !cancelled() && needs.a.result == 'success' }}", {"needs.a.result": "success"}, ON))
        self.assertFalse(evaluate("needs.a.result == 'success'", {"needs.a.result": "success"}, dict(ON, **{"success()": False})),
                         "no status function: success() is implied")
        self.assertTrue(evaluate("steps.x.outputs.found == 'false'", {"steps.x.outputs.found": "FALSE"}, ON),
                        "strings compare without case")
        self.assertFalse(evaluate("steps.x.outputs.found == 'false'", {}, ON), "an output never written is ''")
        with self.assertRaises(ValueError):
            evaluate("needs.a.result === 1", {}, ON)

    def test_every_job_runs_on_a_good_run(self):
        self.assertEqual(set(replay(self.jobs).values()), {"success"})

    def test_the_forecasts_start_and_the_measured_half_never_wait_on_each_other(self):
        got = replay(self.jobs, ends={"start-forecast": "failure"})
        self.assertEqual({n: r for n, r in got.items() if n != "start-forecast"},
                         {"measured": "success", "nowcast": "success", "r2-measured": "success", "r2-nowcast": "success"})
        got = replay(self.jobs, ends={"measured": "failure"})
        self.assertEqual(got["start-forecast"], "success", "the forecast still starts when MRMS is down")

    def test_a_failed_measured_job_publishes_nothing(self):
        got = replay(self.jobs, ends={"measured": "failure"})
        self.assertEqual({n for n, r in got.items() if r not in ("skipped",)}, {"measured", "start-forecast"})

    def test_a_failed_nowcast_job_still_gives_the_measured_frames_a_second_copy(self):
        got = replay(self.jobs, ends={"nowcast": "failure"})
        self.assertEqual((got["r2-measured"], got["r2-nowcast"]), ("success", "success"))

    def test_a_failed_r2_copy_never_stops_the_next_one(self):
        got = replay(self.jobs, ends={"r2-measured": "failure"})
        self.assertEqual(got["r2-nowcast"], "success")
        got = replay(self.jobs, ends={"r2-measured": "failure", "nowcast": "failure"})
        self.assertEqual(got["r2-nowcast"], "success", "the measured frames still get their second chance")

    def test_an_empty_restore_is_said_in_each_workflows_summary(self):
        for path, job, restore in ((RADAR, "measured", "Restore the published frames"),
                                   (FORECAST, "forecast", "Restore the published forecast")):
            steps = steps_of(jobs_of(path)[job]["text"])
            names = [s["name"] for s in steps]
            self.assertEqual(steps[names.index(restore)]["id"], "restore", path)
            said = steps[names.index("Say so when the restore found nothing")]
            self.assertEqual(said["if"], "steps.restore.outputs.cache-matched-key == ''", path)
            self.assertIn("::warning::", said["text"], path)
            self.assertIn("B-346", said["text"], path)
            self.assertNotIn("Pages", said["text"], path)
            self.assertEqual(names.index(restore) + 1, names.index("Say so when the restore found nothing"), path)


class FarWorkflowTests(unittest.TestCase):
    """forecast-far.yml: the far tier's own workflow (SeaWise D-447, plan sections 3.2 to 3.5)."""

    PATH = FAR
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
        self.assertIn("persist-credentials: false", self.step("actions/checkout@v7")["text"])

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
        for module in ("test_far", "test_far_gate", "test_render", "test_prune", "test_publish_r2"):
            self.assertIn(module, line.split())
        self.assertLess(self.names.index("Unit tests for the renderer maths, the gates and the publisher"),
                        self.names.index("Ask again whether the far tier needs drawing"))


class KeepRuleTests(unittest.TestCase):
    """publish_r2.KEEP_RULES is the prune's keep rule as the workflows run it (B-331): one fact, pinned in both places;
    and each workflow prunes only folders its own publish owns (layers.py, B-413)."""

    PRUNE = re.compile(r"python prune\.py --dir (\S+) --keep-newer-than (\d+)((?: --[a-z-]+)*)")

    def test_every_prune_line_matches_the_publishers_table(self):
        import publish_r2
        found = {}
        for path, root in ((RADAR, "public"), (FORECAST, "public"), (REGIONAL, "site"), (FAR, "site")):
            for d, minutes, flags in self.PRUNE.findall(text_of(path)):
                self.assertTrue(d == root or d.startswith(root + "/"), d)
                key = d[len(root) + 1:] + "/" if d != root else ""
                self.assertNotIn(key, found, f"{key or 'the root'} is pruned by one workflow only")
                found[key] = (int(minutes), "--from-replacement" in flags, "--unstamped-as-old-as-stamped" in flags)
        self.assertEqual(found, publish_r2.KEEP_RULES)

    def test_each_main_workflow_prunes_only_its_own_layers(self):
        import layers
        for path, owner in ((RADAR, "measured"), (FORECAST, "forecast")):
            for d, _, _ in self.PRUNE.findall(text_of(path)):
                key = d[len("public") + 1:] + "/" if d != "public" else ""
                self.assertTrue(layers.owns(owner, key + "x.png"), f"{path} prunes {d}")


if __name__ == "__main__":
    unittest.main()
