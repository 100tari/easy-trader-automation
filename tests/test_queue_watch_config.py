import base64
import json
import tempfile
import time
import unittest
from pathlib import Path

from queue_watch.config import (
    MAX_WATCHES,
    GlobalSettings,
    WatchSettings,
    combined_quantity_warnings,
    globals_from_dict,
    globals_to_dict,
    resolved_quantity,
    strip_runtime,
    validate_all,
    validate_globals,
    validate_watch,
    watch_from_dict,
    watch_to_dict,
)
from queue_watch.signals import SignalConfig
from queue_watch.tokens import (
    customer_isin,
    read_ls_cookie,
    read_token,
    token_expiry,
    token_valid_for,
)


def make_jwt(payload: dict) -> str:
    h = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).decode().rstrip("=")
    p = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{h}.{p}.fake_sig"


class TestConfigRoundtrip(unittest.TestCase):
    def test_roundtrip_json(self):
        w = WatchSettings(
            id="w1", symbol="خزامیا", isin="IRO1ZMYD0001", ins_code="2589887561569709",
            name="زامیاد", queue_side="sell", action="sell",
            signals=SignalConfig(drop_from_peak_pct=40.0, drop_rate_pct=20.0),
            qty_mode="shares", qty_value=10000, holding=50000, max_order=10000, account=1,
        )
        g = GlobalSettings(dry_run=False, session_start="09:15:00")
        state = {"globals": globals_to_dict(g), "watches": [watch_to_dict(w)]}

        dumped = json.dumps(state)
        loaded = json.loads(dumped)

        g2 = globals_from_dict(loaded["globals"])
        w2 = watch_from_dict(loaded["watches"][0])
        self.assertEqual(g, g2)
        self.assertEqual(w, w2)

    def test_from_dict_ignores_unknown_and_fills_missing(self):
        raw_w = {"id": "w2", "symbol": "فولاد", "extra_garbage": 123}
        w = watch_from_dict(raw_w)
        self.assertEqual(w.id, "w2")
        self.assertEqual(w.symbol, "فولاد")
        self.assertEqual(w.action, "alarm")
        self.assertEqual(w.signals.mode, "any")

        raw_g = {"step_interval_s": 0.5, "bogus_key": True}
        g = globals_from_dict(raw_g)
        self.assertEqual(g.step_interval_s, 0.5)
        self.assertEqual(g.dry_run, True)

    def test_strip_runtime_clears_arm_state_without_mutating_input(self):
        w = WatchSettings("w1", "فولاد", "IRO1FOLD0001", "123", "فولاد", "buy",
                          armed=True, arm_id=99)
        state = {"globals": {"dry_run": True}, "watches": [watch_to_dict(w)]}
        cleaned = strip_runtime(state)
        self.assertFalse(cleaned["watches"][0]["armed"])
        self.assertEqual(cleaned["watches"][0]["arm_id"], 0)
        self.assertTrue(state["watches"][0]["armed"])
        self.assertEqual(state["watches"][0]["arm_id"], 99)


class TestWatchValidation(unittest.TestCase):
    def _base_watch(self, **kw):
        defaults = dict(
            id="w1", symbol="خزامیا", isin="IRO1ZMYD0001", ins_code="2589887561569709",
            name="زامیاد", queue_side="sell", action="alarm",
            signals=SignalConfig(drop_from_peak_pct=50.0),
        )
        defaults.update(kw)
        return WatchSettings(**defaults)

    def test_alarm_watch_needs_no_quantity(self):
        w = self._base_watch(action="alarm", qty_value=0, holding=0, max_order=0)
        self.assertEqual(validate_watch(w), [])

    def test_trade_watch_rejects_zero_quantity_and_overholding(self):
        w_zero = self._base_watch(action="sell", qty_mode="shares", qty_value=0, holding=1000, max_order=100)
        self.assertTrue(len(validate_watch(w_zero)) > 0)

        w_over = self._base_watch(action="sell", qty_mode="shares", qty_value=2000, holding=1000, max_order=100)
        self.assertTrue(len(validate_watch(w_over)) > 0)

    def test_trade_watch_rejects_too_many_chunks(self):
        # 1,000,000 with max_order 1,000 is 1000 chunks > MAX_CHUNKS (20)
        w = self._base_watch(action="sell", qty_mode="shares", qty_value=1_000_000,
                              holding=1_000_000, max_order=1_000)
        self.assertTrue(len(validate_watch(w)) > 0)

    def test_max_order_zero_needs_broker_max(self):
        w = self._base_watch(action="sell", qty_mode="shares", qty_value=50_000,
                              holding=50_000, max_order=0)
        errs = validate_watch(w, broker_max_order=None)
        self.assertTrue(any("per-order maximum" in e.lower() or "broker" in e.lower() for e in errs))

        errs_ok = validate_watch(w, broker_max_order=100_000)
        self.assertEqual(errs_ok, [])

    def test_buy_watch_valid_without_holding_and_rejects_percent(self):
        w_buy = self._base_watch(action="buy", queue_side="buy", qty_mode="shares",
                                 qty_value=50_000, holding=0, max_order=50_000)
        self.assertEqual(validate_watch(w_buy), [])
        self.assertEqual(resolved_quantity(w_buy), 50_000)

        w_buy_pct = self._base_watch(action="buy", queue_side="buy", qty_mode="percent",
                                     qty_value=50.0, holding=0, max_order=50_000)
        self.assertTrue(len(validate_watch(w_buy_pct)) > 0)

    def test_shares_must_be_whole_number(self):
        w = self._base_watch(action="sell", qty_mode="shares", qty_value=100.5,
                              holding=1000, max_order=100)
        self.assertTrue(len(validate_watch(w)) > 0)

    def test_requires_at_least_one_signal(self):
        w = self._base_watch(signals=SignalConfig(
            drop_from_peak_pct=None, drop_rate_pct=None, floor_shares=None,
            floor_rials=None, order_count_drop_pct=None,
        ))
        self.assertTrue(any("signal" in e.lower() for e in validate_watch(w)))

    def test_threshold_ranges(self):
        w_bad_pct = self._base_watch(signals=SignalConfig(drop_from_peak_pct=150.0))
        self.assertTrue(len(validate_watch(w_bad_pct)) > 0)
        w_zero_pct = self._base_watch(signals=SignalConfig(drop_from_peak_pct=0.0))
        self.assertTrue(len(validate_watch(w_zero_pct)) > 0)

        w_bad_floor = self._base_watch(signals=SignalConfig(floor_shares=0))
        self.assertTrue(len(validate_watch(w_bad_floor)) > 0)

        w_bad_window = self._base_watch(signals=SignalConfig(drop_rate_window_s=0))
        self.assertTrue(len(validate_watch(w_bad_window)) > 0)

        w_bad_confirm = self._base_watch(signals=SignalConfig(confirm_polls=0))
        self.assertTrue(len(validate_watch(w_bad_confirm)) > 0)

    def test_unknown_signal_mode_rejected(self):
        w = self._base_watch(signals=SignalConfig(mode="xor"))
        self.assertTrue(len(validate_watch(w)) > 0)

    def test_reference_size_must_be_positive(self):
        w = self._base_watch(signals=SignalConfig(reference_size=-10))
        self.assertTrue(len(validate_watch(w)) > 0)


class TestGlobalsAndAllValidation(unittest.TestCase):
    def test_globals_validation(self):
        self.assertEqual(validate_globals(GlobalSettings()), [])
        self.assertTrue(len(validate_globals(GlobalSettings(step_interval_s=0.05))) > 0)
        self.assertTrue(len(validate_globals(GlobalSettings(poll_interval_s=0.2))) > 0)
        self.assertTrue(len(validate_globals(GlobalSettings(max_poll_age_s=0))) > 0)
        self.assertTrue(len(validate_globals(GlobalSettings(chunk_gap_s=-1))) > 0)
        self.assertTrue(len(validate_globals(GlobalSettings(session_start="12:30:00", session_end="09:00:00"))) > 0)
        self.assertTrue(len(validate_globals(GlobalSettings(session_start="bad-time"))) > 0)

    def test_watch_cap_and_duplicate_ids(self):
        w1 = WatchSettings("w1", "S1", "I1", "C1", "N1", "sell")
        w2 = WatchSettings("w1", "S2", "I2", "C2", "N2", "sell")  # duplicate id
        self.assertTrue(any("duplicate" in e.lower() for e in validate_all([w1, w2], GlobalSettings())))

        watches = [WatchSettings(f"w{i}", "S", "I", "C", "N", "sell") for i in range(MAX_WATCHES + 1)]
        self.assertTrue(any("cap" in e.lower() or "maximum" in e.lower() for e in validate_all(watches, GlobalSettings())))

    def test_combined_quantity_warning_for_two_watches_same_stock(self):
        w1 = WatchSettings("w1", "S1", "ISIN1", "C1", "N1", "sell", action="sell",
                           qty_mode="shares", qty_value=40_000, holding=50_000, max_order=50_000, account=1)
        w2 = WatchSettings("w2", "S1", "ISIN1", "C1", "N1", "sell", action="sell",
                           qty_mode="shares", qty_value=30_000, holding=50_000, max_order=50_000, account=1)
        warns = combined_quantity_warnings([w1, w2])
        self.assertEqual(len(warns), 1)
        self.assertIn("ISIN1", warns[0])

        # Different accounts -> no warning
        w2_acc2 = WatchSettings("w2", "S1", "ISIN1", "C1", "N1", "sell", action="sell",
                                qty_mode="shares", qty_value=30_000, holding=50_000, max_order=50_000, account=2)
        self.assertEqual(combined_quantity_warnings([w1, w2_acc2]), [])


class TestTokenHelpers(unittest.TestCase):
    def test_read_token_parses_env_file_fresh(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text('EASYTRADER_BEARER_TOKEN_1="Bearer token_one"\nEASYTRADER_BEARER_TOKEN_2=\'token_two\'\n')
            self.assertEqual(read_token(1, str(env_file)), "token_one")
            self.assertEqual(read_token(2, str(env_file)), "token_two")
            self.assertEqual(read_token(3, str(env_file)), "")

            # Account 1 fallback key
            env_file.write_text('EASYTRADER_BEARER_TOKEN="fallback_token"\n')
            self.assertEqual(read_token(1, str(env_file)), "fallback_token")

            # Dynamic update on re-read
            env_file.write_text('EASYTRADER_BEARER_TOKEN_1="updated_token"\n')
            self.assertEqual(read_token(1, str(env_file)), "updated_token")

    def test_token_valid_for(self):
        now = time.time()
        token_2h = make_jwt({"exp": now + 7200, "customer_isin": "CUST123"})
        token_10s = make_jwt({"exp": now + 10, "customer_isin": "CUST123"})
        dummy_token = "test-dummy-token"

        self.assertTrue(token_valid_for(token_2h, 60.0, now))
        self.assertFalse(token_valid_for(token_10s, 60.0, now))
        self.assertFalse(token_valid_for(dummy_token, 60.0, now))
        self.assertFalse(token_valid_for("", 60.0, now))

    def test_customer_isin_claim(self):
        token_with_claim = make_jwt({"exp": 1234567890, "customer_isin": "CUST123"})
        token_without_claim = make_jwt({"exp": 1234567890})
        self.assertEqual(customer_isin(token_with_claim), "CUST123")
        self.assertEqual(customer_isin(token_without_claim), "")
        self.assertEqual(customer_isin("not-a-jwt"), "")

    def test_read_ls_cookie(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text('EASYTRADER_LS_COOKIE_1="cookie_val"\n')
            self.assertEqual(read_ls_cookie(1, str(env_file)), "cookie_val")
            self.assertIsNone(read_ls_cookie(2, str(env_file)))
