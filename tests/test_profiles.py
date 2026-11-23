import os
import tempfile
import unittest
from unittest import mock

from gui.profiles import list_profiles, load_profile, save_profile, delete_profile
from tests import cp1252_open


class TestProfiles(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmpdir.name, "profiles")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_list_profiles_missing_dir_returns_empty_list(self):
        self.assertEqual(list_profiles(self.dir), [])

    def test_save_then_list_then_load_round_trip(self):
        orders = [{"symbolIsin": "X", "price": 100, "quantity": 10, "side": 0}]
        timing = {"RAMP_START_TIME": "08:44:57.500", "ORDER_CAP": "8"}
        save_profile("morning", orders, timing, self.dir)

        self.assertEqual(list_profiles(self.dir), ["morning"])

        loaded = load_profile("morning", self.dir)
        self.assertEqual(loaded, {"orders": orders, "timing": timing})

    def test_list_profiles_sorted(self):
        save_profile("zeta", [], {}, self.dir)
        save_profile("alpha", [], {}, self.dir)
        self.assertEqual(list_profiles(self.dir), ["alpha", "zeta"])

    def test_load_profile_missing_raises_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            load_profile("nonexistent", self.dir)

    def test_save_profile_overwrites_existing(self):
        save_profile("p", [{"a": 1}], {"x": "1"}, self.dir)
        save_profile("p", [{"a": 2}], {"x": "2"}, self.dir)
        self.assertEqual(load_profile("p", self.dir), {"orders": [{"a": 2}], "timing": {"x": "2"}})

    def test_delete_profile_removes_it(self):
        save_profile("p", [], {}, self.dir)
        delete_profile("p", self.dir)
        self.assertEqual(list_profiles(self.dir), [])

    def test_delete_profile_missing_is_noop(self):
        delete_profile("nonexistent", self.dir)  # must not raise

    def test_load_profile_persian_under_cp1252_locale_default(self):
        # Profiles are saved UTF-8 (ensure_ascii=False) and carry Persian
        # symbol names; loading must not depend on the Windows locale default.
        orders = [{
            "symbol": "کاوان",
            "symbolName": "مس کاوان نماد",
            "symbolIsin": "IRO1KVAN0001",
            "price": 37150,
            "quantity": 1,
            "side": 0,
        }]
        save_profile("kavan", orders, {}, self.dir)
        with mock.patch("builtins.open", side_effect=cp1252_open):
            loaded = load_profile("kavan", self.dir)
        self.assertEqual(loaded["orders"], orders)


if __name__ == "__main__":
    unittest.main()
