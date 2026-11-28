"""F5: preflight buying-power + min-order-value checks (GET easy/api/money)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from broker.orders import (
    BuyingPowerError,
    check_buying_power,
    get_money,
    order_cost_rial,
)

SAMPLE_MONEY = {
    "avandCredit": 0, "block": 0, "blockT2": 0,
    "buyPowerT0": 5_739_911_426, "buyPowerT1": 5_739_911_426, "buyPowerT2": 5_739_911_426,
    "credit": 0, "hamiBalance": 5_739_795_189, "marginBlock": 0,
    "t0": 5_897_172_585, "t1": 5_746_615_785, "t2": 5_739_911_426,
    "walletWithdrawBalanceT0": 5_739_911_426, "warrantValueCredit": 0, "withdrawBlockT2": 0,
}


def make_session(payload, status=200, capture=None):
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=payload)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()

    def get(url, **kwargs):
        if capture is not None:
            capture.append((url, kwargs))
        return cm

    session.get = get
    return session


class TestOrderCost(unittest.TestCase):
    def test_cost_is_price_times_quantity(self):
        self.assertEqual(order_cost_rial({"price": 266_704, "quantity": 2500}), 666_760_000)

    def test_side_agnostic_and_missing_defaults_zero(self):
        self.assertEqual(order_cost_rial({}), 0)
        self.assertEqual(order_cost_rial({"price": 100, "quantity": 2, "side": 1}), 200)


class TestGetMoney(unittest.TestCase):
    def test_get_money_request_shape(self):
        captured = []
        session = make_session(SAMPLE_MONEY, capture=captured)
        data = asyncio.run(get_money(session, {"authorization": "Bearer X"}, base_url="https://api-mts.orbis.easytrader.ir"))
        self.assertEqual(data["buyPowerT2"], 5_739_911_426)
        url, kwargs = captured[0]
        self.assertEqual(url, "https://api-mts.orbis.easytrader.ir/easy/api/money")
        self.assertEqual(kwargs["headers"]["authorization"], "Bearer X")

    def test_non_200_raises(self):
        session = make_session({}, status=403)
        with self.assertRaises(OSError):
            asyncio.run(get_money(session, {}))


class TestCheckBuyingPower(unittest.TestCase):
    def test_sufficient_buy_power_passes(self):
        check_buying_power(SAMPLE_MONEY, [{"price": 100, "quantity": 1}])

    def test_insufficient_buy_power_raises(self):
        with self.assertRaises(BuyingPowerError):
            check_buying_power(SAMPLE_MONEY, [{"price": 1, "quantity": 10**12}])

    def test_multi_order_sum_checked(self):
        orders = [{"price": 1000, "quantity": 1000}] * 10**6
        with self.assertRaises(BuyingPowerError):
            check_buying_power(SAMPLE_MONEY, orders)

    def test_t0_t1_t2_selection(self):
        money = dict(SAMPLE_MONEY, buyPowerT0=10, buyPowerT1=100, buyPowerT2=1000)
        order = [{"price": 1, "quantity": 50}]
        check_buying_power(money, order, t="T2")
        check_buying_power(money, order, t="T1")
        with self.assertRaises(BuyingPowerError):
            check_buying_power(money, order, t="T0")

    def test_default_t2_matches_live_app(self):
        money = dict(SAMPLE_MONEY, buyPowerT0=10, buyPowerT1=100, buyPowerT2=1000)
        check_buying_power(money, [{"price": 1, "quantity": 50}])  # T2 default

    def test_sell_orders_do_not_require_buy_power(self):
        check_buying_power(dict(SAMPLE_MONEY, buyPowerT2=0), [{"price": 100, "quantity": 5, "side": 1}])

    def test_buffer_pct_reduces_available(self):
        money = dict(SAMPLE_MONEY, buyPowerT2=1000)
        check_buying_power(money, [{"price": 1, "quantity": 900}], buffer_pct=0.0)
        with self.assertRaises(BuyingPowerError):
            check_buying_power(money, [{"price": 1, "quantity": 900}], buffer_pct=0.2)

    def test_min_order_value_rial(self):
        money = dict(SAMPLE_MONEY, buyPowerT2=10**12)
        # live: 8006 minimum buy value 500k TOMAN = 5,000,000 RIAL; opt-in param
        check_buying_power(money, [{"price": 1000, "quantity": 5000}], min_order_value_rial=5_000_000)
        with self.assertRaises(BuyingPowerError):
            check_buying_power(money, [{"price": 1000, "quantity": 1}], min_order_value_rial=5_000_000)

    def test_missing_fields_raise(self):
        with self.assertRaises(BuyingPowerError):
            check_buying_power({}, [{"price": 1, "quantity": 1}])

    def test_error_message_informative(self):
        try:
            check_buying_power(dict(SAMPLE_MONEY, buyPowerT2=5), [{"price": 100, "quantity": 1}])
        except BuyingPowerError as e:
            self.assertIn("buyPowerT2", str(e))
        else:
            self.fail("expected BuyingPowerError")


if __name__ == "__main__":
    unittest.main()
