import os
import stat
import tempfile
import unittest
from unittest import mock

from gui.config_io import read_env, write_env, load_orders, dump_orders


class TestReadEnv(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmpdir.name, ".env")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_missing_file_returns_empty_dict(self):
        self.assertEqual(read_env(self.path), {})

    def test_parses_simple_key_value(self):
        with open(self.path, "w") as f:
            f.write("URL=https://example.com\nORDER_CAP=8\n")
        self.assertEqual(
            read_env(self.path),
            {"URL": "https://example.com", "ORDER_CAP": "8"},
        )

    def test_strips_surrounding_quotes(self):
        with open(self.path, "w") as f:
            f.write("ORDERS_TO_PLACE='[{\"a\": 1}]'\n")
        self.assertEqual(read_env(self.path), {"ORDERS_TO_PLACE": '[{"a": 1}]'})

    def test_skips_comments_and_blank_lines(self):
        with open(self.path, "w") as f:
            f.write("# a comment\n\nKEY=value\n")
        self.assertEqual(read_env(self.path), {"KEY": "value"})


class TestWriteEnv(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmpdir.name, ".env")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_creates_file_with_given_keys(self):
        write_env({"URL": "https://x", "ORDER_CAP": "8"}, self.path)
        self.assertEqual(
            read_env(self.path),
            {"URL": "https://x", "ORDER_CAP": "8"},
        )

    def test_updates_existing_key_in_place(self):
        with open(self.path, "w") as f:
            f.write("# header comment\nURL=https://old\nORDER_CAP=8\n")
        write_env({"URL": "https://new"}, self.path)
        with open(self.path) as f:
            lines = f.read().splitlines()
        self.assertEqual(
            lines,
            ["# header comment", "URL=https://new", "ORDER_CAP=8"],
        )

    def test_appends_new_key_not_previously_present(self):
        with open(self.path, "w") as f:
            f.write("URL=https://x\n")
        write_env({"ORDER_CAP": "8"}, self.path)
        with open(self.path) as f:
            lines = f.read().splitlines()
        self.assertEqual(lines, ["URL=https://x", "ORDER_CAP=8"])

    def test_preserves_unrelated_keys_and_comments(self):
        with open(self.path, "w") as f:
            f.write("# keep me\nURL=https://x\nUNRELATED=1\n")
        write_env({"URL": "https://new"}, self.path)
        with open(self.path) as f:
            content = f.read()
        self.assertIn("# keep me", content)
        self.assertIn("UNRELATED=1", content)

    @unittest.skipUnless(os.name == "posix", "requires POSIX file modes")
    def test_rewrite_keeps_env_private_without_reusing_stale_temp(self):
        write_env({"TOKEN": "test-secret"}, self.path)
        os.chmod(self.path, 0o600)
        stale = self.path + ".tmp"
        with open(stale, "w", encoding="utf-8") as f:
            f.write("stale")
        os.chmod(stale, 0o644)

        write_env({"ORDER_CAP": "8"}, self.path)

        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(read_env(self.path), {"TOKEN": "test-secret", "ORDER_CAP": "8"})
        with open(stale, encoding="utf-8") as f:
            self.assertEqual(f.read(), "stale")

    def test_failed_replace_preserves_old_env_and_cleans_temp(self):
        write_env({"TOKEN": "test-old"}, self.path)
        with mock.patch("os.replace", side_effect=OSError("simulated replace failure")):
            with self.assertRaisesRegex(OSError, "simulated replace failure"):
                write_env({"TOKEN": "test-new"}, self.path)

        self.assertEqual(read_env(self.path), {"TOKEN": "test-old"})
        self.assertEqual(os.listdir(self.tmpdir.name), [".env"])


class TestOrdersRoundTrip(unittest.TestCase):
    def test_load_orders_missing_key_returns_empty_list(self):
        self.assertEqual(load_orders({}), [])

    def test_load_orders_invalid_json_returns_empty_list(self):
        self.assertEqual(load_orders({"ORDERS_TO_PLACE": "not json"}), [])

    def test_load_orders_parses_valid_json(self):
        env = {"ORDERS_TO_PLACE": '[{"symbolIsin": "X", "price": 100, "quantity": 10, "side": 0}]'}
        self.assertEqual(
            load_orders(env),
            [{"symbolIsin": "X", "price": 100, "quantity": 10, "side": 0}],
        )

    def test_dump_orders_round_trips_with_load_orders(self):
        orders = [{"symbolIsin": "X", "symbolName": "بتیس", "price": 100, "quantity": 10, "side": 0}]
        dumped = dump_orders(orders)
        self.assertEqual(load_orders({"ORDERS_TO_PLACE": dumped}), orders)


if __name__ == "__main__":
    unittest.main()
