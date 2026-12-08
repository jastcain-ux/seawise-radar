"""Who owns which keys in the one R2 bucket, and the carried folder's tidy (SeaWise B-413). No network."""
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

import layers as l
import publish_r2

# Every layer's pointer as R2 holds it today, by the workflow that draws it.
POINTERS = {
    "measured": ("observed/manifest.json", "lightning/index.json", "nowcast/manifest.json"),
    "forecast": ("manifest.json", "wind/manifest.json", "cloud/manifest.json"),
    "regional": ("forecast-regional/manifest.json",),
    "far": ("forecast-far/manifest.json", "forecast-far/regional/manifest.json", "forecast-far/wind/manifest.json",
            "forecast-far/cloud/manifest.json"),
}

# A carry of the one workflow before the split: every layer radar.yml drew, in one folder.
OLD_CARRY = {
    "manifest.json": b"forecast manifest",
    "gulf-east-refc-0015-20261208T1300Z.png": b"forecast frame",
    "national-refc-0015-20261208T1300Z.png": b"forecast national",
    "observed/manifest.json": b"measured manifest",
    "observed/gulf-east-20261208T1350Z-r1.png": b"measured frame",
    "observed/gulf-east-coverage-abc.png": b"where no radar sees",
    "lightning/index.json": b"lightning index",
    "lightning/gulf-east.json": b"strikes",
    "nowcast/manifest.json": b"nowcast manifest",
    "nowcast/gulf-east-20261208T1400Z.png": b"projection",
    "wind/manifest.json": b"wind manifest",
    "wind/national-wind-0060-20261208T1300Z.png": b"wind",
    "cloud/manifest.json": b"cloud manifest",
    "cloud/national-cloud-0060-20261208T1300Z.png": b"cloud",
}


def folder(files):
    root = tempfile.mkdtemp()
    for key, body in files.items():
        path = os.path.join(root, *key.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(body)
    return root


def contents(root):
    out = {}
    for d, _, names in os.walk(root):
        for n in names:
            path = os.path.join(d, n)
            with open(path, "rb") as f:
                out[os.path.relpath(path, root).replace(os.sep, "/")] = f.read()
    return out


class OwnershipTests(unittest.TestCase):

    def test_a_key_belongs_to_its_top_folder_and_a_root_file_to_the_forecast(self):
        self.assertEqual(l.folder_of("manifest.json"), "")
        self.assertEqual(l.folder_of("observed/x.png"), "observed/")
        self.assertEqual(l.folder_of("forecast-far/wind/manifest.json"), "forecast-far/")
        self.assertTrue(l.owns("forecast", "gulf-east-refc-0015-20261208T1300Z.png"))
        self.assertFalse(l.owns("measured", "gulf-east-refc-0015-20261208T1300Z.png"))

    def test_every_pointer_has_exactly_one_owner_and_the_tiers_have_none_of_the_main_publishes(self):
        for who, pointers in POINTERS.items():
            for key in pointers:
                owners = [o for o in l.OWNERS if l.owns(o, key)]
                if who in l.OWNERS:
                    self.assertEqual(owners, [who], key)
                else:
                    self.assertEqual(owners, [], f"{key} is the {who} tier's alone, under its own prefix")
                    self.assertIn(l.folder_of(key), l.TIERS, key)

    def test_the_two_main_publishes_own_no_folder_in_common_and_no_tier(self):
        self.assertEqual(set(l.OWNERS["measured"]) & set(l.OWNERS["forecast"]), set())
        for tier in l.TIERS:
            for owner in l.OWNERS:
                self.assertNotIn(tier, l.OWNERS[owner], owner)

    def test_every_keep_rule_and_the_lightning_folder_has_an_owner(self):
        # One fact with publish_r2.KEEP_RULES: a layer the publisher keeps a rule for is a layer someone publishes.
        for directory in list(publish_r2.KEEP_RULES) + ["lightning/"]:
            top = l.folder_of(directory + "x")
            owners = [o for o in l.OWNERS if top in l.OWNERS[o]]
            tiers = [t for t in l.TIERS if top == t]
            self.assertEqual(len(owners) + len(tiers), 1, directory)

    def test_each_owners_required_pointer_is_its_own(self):
        for owner, required in publish_r2.REQUIRED_BY_OWNER.items():
            for key in required:
                self.assertTrue(l.owns(owner, key), (owner, key))
        self.assertEqual(set(publish_r2.REQUIRED_BY_OWNER), set(l.OWNERS))


class KeepOnlyTests(unittest.TestCase):

    def test_the_measured_workflow_keeps_its_three_layers_of_an_old_carry_byte_for_byte(self):
        root = folder(OLD_CARRY)
        removed = l.keep_only(root, "measured")
        self.assertEqual(contents(root), {k: v for k, v in OLD_CARRY.items()
                                          if k.split("/")[0] in ("observed", "lightning", "nowcast")})
        self.assertEqual(removed, {"": 3, "wind/": 2, "cloud/": 2})

    def test_the_forecast_workflow_keeps_the_root_wind_and_cloud_of_an_old_carry_byte_for_byte(self):
        root = folder(OLD_CARRY)
        removed = l.keep_only(root, "forecast")
        self.assertEqual(contents(root), {k: v for k, v in OLD_CARRY.items()
                                          if "/" not in k or k.split("/")[0] in ("wind", "cloud")})
        self.assertEqual(removed, {"observed/": 3, "lightning/": 2, "nowcast/": 2})

    def test_a_folder_already_its_owners_is_left_as_it_is(self):
        for owner in l.OWNERS:
            root = folder(OLD_CARRY)
            l.keep_only(root, owner)
            before = contents(root)
            self.assertEqual(l.keep_only(root, owner), {}, owner)
            self.assertEqual(contents(root), before, owner)

    def test_an_empty_restore_has_nothing_to_tidy(self):
        missing = os.path.join(tempfile.mkdtemp(), "public")
        self.assertEqual(l.keep_only(missing, "measured"), {})
        self.assertFalse(os.path.exists(missing))

    def test_main_says_what_it_removed_and_always_succeeds(self):
        root = folder(OLD_CARRY)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(l.main(["--dir", root, "--keep", "measured"]), 0)
        self.assertIn("removed another workflow's", printed.getvalue())
        self.assertIn("B-413", printed.getvalue())
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(l.main(["--dir", root, "--keep", "measured"]), 0)
        self.assertIn("holds only the measured layers", printed.getvalue())
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(l.main(["--dir", os.path.join(root, "absent"), "--keep", "forecast"]), 0)
        self.assertIn("is not there", printed.getvalue(), "an empty restore is not a folder holding only its layers")

    def test_a_tidy_that_breaks_warns_and_still_succeeds(self):
        # The runner then keeps the extra files; publish_r2.py --layers never publishes them (test_publish_r2).
        root = folder(OLD_CARRY)
        printed = io.StringIO()
        with mock.patch.object(l.shutil, "rmtree", side_effect=PermissionError("denied")), \
                contextlib.redirect_stdout(printed):
            self.assertEqual(l.main(["--dir", root, "--keep", "measured"]), 0)
        self.assertIn("::warning::", printed.getvalue())

    def test_an_unknown_owner_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            l.main(["--dir", "public", "--keep", "everything"])


if __name__ == "__main__":
    unittest.main()
