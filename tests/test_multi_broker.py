import contextlib
import io
import json
import os
import time
import unittest
from unittest import mock

from race_to_open import cli, runner
from race_to_open.config import RunConfig


ORDER = {
    "symbolIsin": "IRO1TEST0001",
    "symbolName": "نماد آزمایشی",
    "price": 2474,
    "quantity": 3,
    "side": 0,
}


class TestBrokerSelection(unittest.TestCase):
    def test_legacy_mofid_configuration(self):
        config = RunConfig.from_env({"URL": "http://127.0.0.1/order", "NUM_ACCOUNTS": "2"})
        self.assertEqual(config.broker_id, "mofid")
        self.assertEqual(config.url, "http://127.0.0.1/order")
        self.assertEqual(config.num_accounts, 2)

    def test_explicit_broker_overrides_env_but_ignores_mofid_url(self):
        config = RunConfig.from_env(
            {"BROKER": "mofid", "URL": "http://127.0.0.1/order"}, broker_id="bmi"
        )
        self.assertEqual(config.broker_id, "bmi")
        self.assertEqual(config.url, "https://api2.bmibourse.ir/Web/V1/Order/Post")

    def test_invalid_selected_broker_is_not_a_fallback(self):
        for value in ("mofidd", ""):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Unknown broker"):
                RunConfig.from_env({"BROKER": value})


class TestBrokerPreview(unittest.TestCase):
    def test_mobin_preview_uses_the_tadbir_day_order_mapping(self):
        from broker.registry import get_broker

        broker = get_broker("mobin")
        self.assertEqual(broker.portal_url, "https://online.mobinsb.ir/")
        self.assertEqual(broker.resolve_order_url("https://wrong.invalid"), "https://api3.mobinsb.ir/Web/V1/Order/Post")
        for side, expected in (("buy", 65), ("sell", 86)):
            with self.subTest(side=side):
                payload = broker.preview_payload(dict(ORDER, side=side, authorization="never-copy"))
                self.assertEqual(payload["orderSide"], expected)
                self.assertEqual(payload["orderValidity"], 74)
                self.assertEqual(payload["orderCount"], ORDER["quantity"])
                self.assertNotIn("authorization", payload)
        self.assertFalse(broker.supports_run_now)

    def test_farabi_maps_day_buy_and_sell_to_the_helium_order_contract(self):
        from broker.registry import get_broker

        broker = get_broker("farabi")
        self.assertEqual(broker.portal_url, "https://farabixo.irfarabi.com/")
        self.assertEqual(broker.order_url, "https://gateway.farabixo.com/api/v2/orders")
        for side, wire_side in ((0, 1), (1, 2)):
            with self.subTest(side=side):
                payload = broker.preview_payload(
                    dict(ORDER, side=side, authorization="never-copy", marginSource=2)
                )
                self.assertRegex(
                    payload.pop("validityDate"),
                    r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$",
                )
                self.assertEqual(payload, {
                    "orderExecutionType": "Desktop-Helium-Order",
                    "instrumentIdentification": ORDER["symbolIsin"],
                    "orderSide": wire_side,
                    "parentId": 0,
                    "investorBourseCodeId": 0,
                    "validateAssetOnSell": False,
                    "quantity": 3,
                    "price": 2474,
                    "validityType": 1,
                    "deviceType": 1,
                    "strategyLegs": None,
                })

    def test_candidate_payloads(self):
        from broker.registry import get_broker

        cases = [
            ("bmi", 1, {"orderCount": 3, "orderPrice": 2474, "orderSide": 86, "orderValidity": 74}),
            ("ordibehesht", 0, {"orderCount": 3, "orderPrice": 2474, "orderSide": 65, "orderValidity": 74}),
            ("danayan", 1, {"quantity": 3, "price": 2474, "orderSide": 2, "orderValidityType": 1}),
            ("alvand", 1, {"quantity": 3, "price": 2474, "side": "SIDE_SELL", "insMaxLcode": ORDER["symbolIsin"]}),
            ("bidar", 0, {"quantity": "3", "price": "2474", "type": "LIMIT", "validity": "DAY"}),
        ]
        for name, side, fields in cases:
            with self.subTest(name=name):
                payload = get_broker(name).preview_payload(dict(ORDER, side=side, cookie="never-copy"))
                self.assertEqual({key: payload[key] for key in fields}, fields)
                self.assertNotIn("cookie", payload)

    def test_preview_rejects_unverified_sides_and_invalid_inputs(self):
        from broker.registry import get_broker

        with self.assertRaisesRegex(ValueError, "sell"):
            get_broker("bidar").preview_payload(dict(ORDER, side=1))
        for change in ({"side": 3}, {"quantity": 0}, {"validityType": 2}, {"price": True}, {"price": 25.5}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                get_broker("danayan").preview_payload(dict(ORDER, **change))

    def test_whole_rial_prices_from_the_gui_become_integers(self):
        from broker.registry import get_broker

        payload = get_broker("bmi").preview_payload(dict(ORDER, price=2474.0))
        self.assertIs(type(payload["orderPrice"]), int)


class TestBrokerRouting(unittest.IsolatedAsyncioTestCase):
    async def test_preview_never_authenticates_or_constructs_http_session(self):
        env = {
            "BROKER": "mofid",
            "ORDERS_TO_PLACE": json.dumps([dict(ORDER, authorization="secret-in-order")]),
            "EASYTRADER_BEARER_TOKEN_1": "secret-in-env",
            "SAFE_RATE_PER_SEC": "invalid scheduling value",
        }
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("race_to_open.config.load_env"), \
                mock.patch.object(cli, "acquire_tokens") as login, \
                mock.patch.object(cli.aiohttp, "ClientSession") as session, contextlib.redirect_stdout(out):
            await cli.main(["--broker", "bidar", "--preview"])
        login.assert_not_called()
        session.assert_not_called()
        self.assertIn("api.bidartrader.ir/trader/v1/order/buy", out.getvalue())
        self.assertIn('"quantity": "3"', out.getvalue())
        self.assertNotIn("secret", out.getvalue())

    async def test_preview_requires_explicit_order_details_before_lookup(self):
        env = {"BROKER": "bmi", "ORDERS_TO_PLACE": '[{"symbol":"TEST","quantity":1}]'}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("race_to_open.config.load_env"), \
                mock.patch("pytse_client.Ticker") as lookup:
            with self.assertRaisesRegex(SystemExit, "explicit"):
                await cli.main(["--preview"])
        lookup.assert_not_called()

    async def test_unverified_brokers_do_not_reach_auth_or_http(self):
        for broker_id in ("bmi", "danayan", "ordibehesht", "alvand", "bidar", "mobin"):
            with self.subTest(broker_id=broker_id), \
                    mock.patch("race_to_open.config.load_env"), \
                    mock.patch.object(cli, "acquire_tokens") as login, \
                    mock.patch.object(cli.aiohttp, "ClientSession") as session:
                with self.assertRaisesRegex(SystemExit, "not verified"):
                    await cli.main(["--broker", broker_id, "--now"])
                login.assert_not_called()
                session.assert_not_called()

    async def test_farabi_cli_preview_ignores_mofid_url_and_does_not_open_a_session(self):
        env = {
            "BROKER": "farabi",
            "URL": "https://mofid.example/order",
            "ORDERS_TO_PLACE": json.dumps([dict(ORDER, side="sell")]),
        }
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("race_to_open.config.load_env"), \
                mock.patch.object(cli, "acquire_tokens") as login, \
                mock.patch.object(cli.aiohttp, "ClientSession") as http_session, \
                contextlib.redirect_stdout(out):
            await cli.main(["--preview"])
        login.assert_not_called()
        http_session.assert_not_called()
        self.assertIn("POST https://gateway.farabixo.com/api/v2/orders", out.getvalue())
        self.assertNotIn("mofid.example", out.getvalue())
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["orderSide"], 2)

    async def test_mofid_runner_uses_the_resolved_url(self):
        session = mock.Mock()
        now = time.time()
        send = mock.AsyncMock(return_value=(200, {"isSuccessful": True}))
        cfg = RunConfig(url="http://127.0.0.1/override", max_sends=1)
        with mock.patch.object(runner, "send_order", send):
            await runner.run_open_window(session, now, now, [ORDER], [{}], cfg, log_fn=mock.Mock())
        send.assert_awaited_once_with(session, ORDER, {}, "acc#1-req#1", url=cfg.url)
