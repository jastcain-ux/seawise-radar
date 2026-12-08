"""forecast.yml's carry check (SeaWise B-331), against a stand-in for GitHub's cache list. No network."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

import carry_check as c

HERE = os.path.dirname(os.path.abspath(__file__))
KEY = "helmcast-forecast-41495299631-1"


class Answers:
    """Hands back one prepared answer per request (an exception is raised); records what was asked."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, req, timeout):
        self.requests.append(req)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return contextlib.closing(io.BytesIO(json.dumps(answer).encode()))


def caches(*keys):
    return {"total_count": len(keys), "actions_caches": [{"key": k, "ref": "refs/heads/main"} for k in keys]}


class CarryCheckTests(unittest.TestCase):

    def test_the_real_answers_shape_reads_as_found(self):
        # The fields of GitHub's answer, as read 2026-11-02 (gh api repos/jastcain-ux/seawise-radar/actions/caches?key=...).
        with open(os.path.join(HERE, "fixtures", "caches-answer.json")) as f:
            answer = json.load(f)
        self.assertEqual(c.find("o/r", answer["actions_caches"][0]["key"], "t", Answers(answer), sleep=lambda s: None), "true")

    def test_the_key_found_is_found_at_once(self):
        ask = Answers(caches(KEY))
        self.assertEqual(c.find("o/r", KEY, "t", ask, sleep=lambda s: None), "true")
        self.assertEqual(len(ask.requests), 1)

    def test_only_the_exact_key_counts_the_filter_being_a_prefix(self):
        ask = Answers(*[caches(KEY + "-again", KEY + "0")] * c.TRIES)  # both start with KEY, as the filter answers
        self.assertEqual(c.find("o/r", KEY, "t", ask, sleep=lambda s: None), "false")

    def test_a_key_listed_late_is_found(self):
        waits = []
        ask = Answers(caches(), caches(), caches(KEY))
        self.assertEqual(c.find("o/r", KEY, "t", ask, sleep=waits.append), "true")
        self.assertEqual(waits, [c.WAIT_S, c.WAIT_S])

    def test_absent_in_every_answer_is_false(self):
        ask = Answers(*[caches()] * c.TRIES)
        self.assertEqual(c.find("o/r", KEY, "t", ask, sleep=lambda s: None), "false")
        self.assertEqual(len(ask.requests), c.TRIES)

    def test_github_never_answering_is_unknown_never_false(self):
        ask = Answers(*[IOError("down")] * c.TRIES)
        self.assertEqual(c.find("o/r", KEY, "t", ask, sleep=lambda s: None, log=lambda *_: None), "unknown")

    def test_one_answer_among_failures_that_lacks_it_is_false(self):
        ask = Answers(IOError("down"), caches(), IOError("down"), IOError("down"))
        self.assertEqual(c.find("o/r", KEY, "t", ask, sleep=lambda s: None, log=lambda *_: None), "false")

    def test_the_request_asks_for_the_key_with_the_token_and_nothing_else(self):
        ask = Answers(caches(KEY))
        c.find("jastcain-ux/seawise-radar", KEY, "secret-token", ask, sleep=lambda s: None)
        req = ask.requests[0]
        url = urllib.parse.urlparse(req.full_url)
        self.assertEqual((url.scheme, url.netloc, url.path),
                         ("https", "api.github.com", "/repos/jastcain-ux/seawise-radar/actions/caches"))
        self.assertEqual(urllib.parse.parse_qs(url.query)["key"], [KEY])
        self.assertEqual(req.get_header("Authorization"), "Bearer secret-token")

    def test_main_writes_the_output_and_without_a_token_says_unknown(self):
        out = tempfile.NamedTemporaryFile(delete=False)
        out.close()
        saved = {n: os.environ.pop(n, None) for n in ("GH_TOKEN", "GITHUB_OUTPUT")}
        argv = sys.argv
        try:
            os.environ["GITHUB_OUTPUT"] = out.name
            sys.argv = ["carry_check.py", "--repo", "o/r", "--key", KEY]
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(c.main(), 0)
            with open(out.name) as f:
                self.assertEqual(f.read(), "found=unknown\n")
            self.assertIn("going on as if it had", printed.getvalue())
        finally:
            sys.argv = argv
            for n, v in saved.items():
                os.environ.pop(n, None)
                if v is not None:
                    os.environ[n] = v
            os.unlink(out.name)


if __name__ == "__main__":
    unittest.main()
