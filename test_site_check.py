"""The whole-site check before each GitHub Pages deploy (SeaWise B-346). No network."""
import contextlib
import io
import os
import sys
import tempfile
import unittest

import site_check as s

WHOLE = ("manifest.json", "a-refc-0015.png", "observed/manifest.json", "observed/n-1250.png", "nowcast/manifest.json",
         "cloud/manifest.json", "wind/manifest.json", "lightning/index.json")


def site(keys):
    root = tempfile.mkdtemp()
    for key in keys:
        path = os.path.join(root, *key.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("{}")
    return root


def run(root):
    """main() on `root`: (what it printed, what it wrote to GITHUB_OUTPUT, its exit code)."""
    out = os.path.join(tempfile.mkdtemp(), "out")
    argv, env = sys.argv, os.environ.get("GITHUB_OUTPUT")
    sys.argv, os.environ["GITHUB_OUTPUT"] = ["site_check.py", "--dir", root], out
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            code = s.main()
    finally:
        sys.argv = argv
        if env is None:
            del os.environ["GITHUB_OUTPUT"]
        else:
            os.environ["GITHUB_OUTPUT"] = env
    with open(out) as f:
        return printed.getvalue(), f.read(), code


class SiteCheckTests(unittest.TestCase):

    def test_a_carried_site_is_whole(self):
        printed, output, code = run(site(WHOLE))
        self.assertEqual((output, code), ("whole=true\n", 0))
        self.assertNotIn("::error::", printed)

    def test_the_measured_site_after_an_empty_restore_is_not(self):
        # What the measured job holds when the restore found nothing: its own frames and lightning, nothing else.
        printed, output, code = run(site(["observed/manifest.json", "observed/n-1250.png", "lightning/index.json"]))
        self.assertEqual((output, code), ("whole=false\n", 0), "it never fails the job")
        for layer in ("manifest.json", "nowcast/manifest.json", "cloud/manifest.json", "wind/manifest.json"):
            self.assertIn(layer, printed)
        self.assertIn("::error::", printed, "a freeze that lasts shows red in the summary")
        self.assertIn("B-346", printed)

    def test_the_six_layers(self):
        # Pinned whole, so a layer dropped from the list fails here (the build reader's N3).
        self.assertEqual(s.LAYERS, ("manifest.json", "observed/manifest.json", "nowcast/manifest.json",
                                    "cloud/manifest.json", "wind/manifest.json", "lightning/index.json"))

    def test_each_layer_alone_missing_is_caught(self):
        for layer in s.LAYERS:
            self.assertEqual(s.missing(site(k for k in WHOLE if k != layer)), [layer], layer)

    def test_a_folder_without_its_pointer_is_missing(self):
        keys = [k for k in WHOLE if k != "wind/manifest.json"] + ["wind/c-wind-0015.png"]
        self.assertEqual(s.missing(site(keys)), ["wind/manifest.json"])

    def test_a_directory_named_as_a_pointer_is_no_pointer(self):
        root = site(k for k in WHOLE if k != "cloud/manifest.json")
        os.makedirs(os.path.join(root, "cloud", "manifest.json"))
        self.assertEqual(s.missing(root), ["cloud/manifest.json"])

    def test_an_empty_or_absent_directory_lacks_everything(self):
        self.assertEqual(s.missing(tempfile.mkdtemp()), list(s.LAYERS))
        self.assertEqual(s.missing(os.path.join(tempfile.mkdtemp(), "nothing")), list(s.LAYERS))

    def test_the_layers_are_the_publishers_pointers(self):
        # One fact in two places: the layers Pages must hold are the directories publish_r2 reads pointers for.
        import publish_r2
        for key in s.LAYERS:
            self.assertTrue(publish_r2.is_pointer(key), key)
            self.assertEqual(publish_r2.pointer_of(publish_r2.directory_of(key)), key)
        # The regional and far tiers are R2's alone, each under its own prefix and workflow: never in a Pages site.
        self.assertEqual({publish_r2.directory_of(k) for k in s.LAYERS} - {"lightning/"},
                         {d for d in publish_r2.KEEP_RULES if not d.startswith(("forecast-regional/", "forecast-far/"))},
                         "a layer with a keep rule and no place here, or the other way round")

    def test_it_needs_only_the_standard_library(self):
        # It runs as python -I -S, as the carry check: no installed package is importable there.
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "site_check.py")) as f:
            imports = {line.split()[1] for line in f if line.startswith(("import ", "from "))}
        self.assertEqual(imports, {"argparse", "os", "sys"})


if __name__ == "__main__":
    unittest.main()
