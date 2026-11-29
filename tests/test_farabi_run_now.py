import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import unittest
from unittest import mock

from race_to_open import cli

ORDER = {"symbolIsin": "IRTKMOFD0001", "price": 645139, "quantity": 10}


class TestFarabiDispatch(unittest.IsolatedAsyncioTestCase):
    async def test_run_now_uses_the_farabi_path_instead_of_mofid_auth_or_burst(self):
        from broker.farabi_submit import Outcome, Submission

        env = {"BROKER": "farabi", "ORDERS_TO_PLACE": json.dumps([ORDER]), "URL": "http://other.invalid"}
        output = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("race_to_open.config.load_env"), \
                mock.patch.object(cli, "acquire_tokens") as mofid, \
                mock.patch.object(cli, "run_open_window") as burst, \
                mock.patch("broker.farabi_submit.submit_batch") as submit, \
                contextlib.redirect_stdout(output):
            async def results():
                yield 1, 1, Submission(Outcome.ACKNOWLEDGED, 200)
            submit.return_value = results()
            await cli.main(["--now"])
        mofid.assert_not_called()
        burst.assert_not_called()
        submit.assert_called_once()
        self.assertEqual(submit.call_args.args[0][0]["instrumentIdentification"], ORDER["symbolIsin"])
        self.assertIn("acknowledged", output.getvalue().lower())

    async def test_farabi_scheduled_run_uses_farabi_batch_and_a_deadline(self):
        from broker.farabi_submit import Outcome, Submission

        async def results():
            yield 1, 1, Submission(Outcome.ACKNOWLEDGED, 200)
        env = {"ORDERS_TO_PLACE": json.dumps([ORDER]), "ORDER_CAP": "1"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("race_to_open.config.load_env"), \
                mock.patch.object(cli, "acquire_tokens") as mofid, \
                mock.patch.object(cli, "resolve_run_epochs", return_value=(100, 101)), \
                mock.patch("broker.farabi_submit.submit_batch", return_value=results()) as submit:
            await cli.main(["--broker", "farabi"])
        mofid.assert_not_called()
        schedule = submit.call_args.kwargs["schedule"]
        self.assertEqual((schedule.start, schedule.target, schedule.end), (100, 101, 102))

    async def test_elapsed_schedule_never_calls_submission(self):
        from broker.farabi_submit import Schedule, prepare_orders, submit_batch

        @contextlib.asynccontextmanager
        async def browser(*_args):
            yield object()

        schedule = Schedule(100, 101, 102, lambda _now: 0.5, clock=lambda: 103)
        with mock.patch("broker.farabi_submit.open_order_page", browser), \
                mock.patch("broker.farabi_submit.submit_on_page") as send:
            results = [r async for r in submit_batch(prepare_orders([ORDER], 1), 1, schedule=schedule)]
        send.assert_not_called()
        self.assertEqual(results[0][2].outcome, "not_sent")

    async def test_farabi_status_cli_uses_the_requested_account_without_sending(self):
        from broker.farabi_submit import Outcome, Submission

        output = io.StringIO()
        with mock.patch("race_to_open.config.load_env"), \
                mock.patch("broker.farabi_submit.lookup_order", new_callable=mock.AsyncMock) as lookup, \
                mock.patch.object(cli, "acquire_tokens") as mofid, contextlib.redirect_stdout(output):
            lookup.return_value = Submission(Outcome.ACKNOWLEDGED, 200, "test-id", "InBook", 2)
            await cli.main(["--broker", "farabi", "--order-status", "test-id", "--account", "2"])
        lookup.assert_awaited_once_with("test-id", 2)
        mofid.assert_not_called()
        self.assertIn("InBook", output.getvalue())
        self.assertIn("2 executed", output.getvalue())

    async def test_cancel_requires_explicit_confirmation(self):
        with mock.patch("race_to_open.config.load_env"), \
                mock.patch("broker.farabi_submit.cancel_order", new_callable=mock.AsyncMock) as cancel:
            with self.assertRaises(SystemExit):
                await cli.main(["--broker", "farabi", "--cancel-order", "test-id"])
        cancel.assert_not_awaited()

    def test_batch_limits_are_validated_before_opening_any_browser(self):
        from broker.farabi_submit import prepare_orders

        for orders, accounts, message in (
            ([ORDER], 0, "positive"),
            ([], 1, "at least one order"),
            ([ORDER] * 30, 2, "at most"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                prepare_orders(orders, accounts)

    def test_live_sell_uses_the_same_portal_order_shape_as_the_preview(self):
        from broker.farabi_submit import prepare_orders

        payload = prepare_orders([dict(ORDER, side="sell")], 1)[0]
        self.assertEqual(payload["orderSide"], 2)
        self.assertIs(payload["validateAssetOnSell"], False)


class TestFarabiBrowser(unittest.IsolatedAsyncioTestCase):
    async def test_batch_checks_order_status_after_sending_rows(self):
        from broker.farabi_submit import Outcome, Submission, prepare_orders, submit_batch

        order_of_operations = []
        page = object()

        @contextlib.asynccontextmanager
        async def browser(*_args):
            yield page

        async def send(_page, payload):
            order_of_operations.append(("send", payload["orderSide"]))
            return Submission(Outcome.ACKNOWLEDGED, 200, f"id-{payload['orderSide']}")

        async def status(order_id, _account, **_kwargs):
            order_of_operations.append(("status", order_id))
            return Submission(Outcome.ACKNOWLEDGED, 200, order_id, "InBook", 0)

        observe = mock.Mock()
        with mock.patch("broker.farabi_submit.open_order_page", browser), \
                mock.patch("broker.farabi_submit.submit_on_page", side_effect=send), \
                mock.patch("broker.farabi_submit.lookup_order", side_effect=status):
            payloads = prepare_orders([ORDER, dict(ORDER, side="sell")], 1)
            results = [r async for r in submit_batch(payloads, 1, on_status=observe)]
        self.assertEqual(order_of_operations, [("send", 1), ("send", 2), ("status", "id-1"), ("status", "id-2")])
        self.assertEqual(len(results), 2)
        self.assertEqual(observe.call_count, 2)

    async def test_retry_is_bounded_and_only_for_pre_submit_failures(self):
        from broker.farabi_submit import Outcome, Submission, submit_on_page

        for outcome, attempts in ((Outcome.NOT_SENT, 2), (Outcome.UNKNOWN, 1), (Outcome.REJECTED, 1)):
            with self.subTest(outcome=outcome), \
                    mock.patch("broker.farabi_submit._evaluate_order_action", return_value=Submission(outcome)) as evaluate, \
                    mock.patch("broker.farabi_submit.asyncio.sleep", new_callable=mock.AsyncMock):
                result = await submit_on_page(mock.Mock(), {})
                self.assertEqual(result.outcome, outcome)
                self.assertEqual(evaluate.await_count, attempts)

    async def test_batch_uses_each_account_profile_once_and_stops_on_unknown(self):
        from broker.farabi_submit import Outcome, Submission, prepare_orders, submit_batch

        opened = []

        @contextlib.asynccontextmanager
        async def browser(account, _root):
            opened.append(account)
            yield account

        verdicts = [Submission(Outcome.ACKNOWLEDGED)] * 2 + [Submission(Outcome.UNKNOWN)]
        with mock.patch("broker.farabi_submit.open_order_page", browser), \
                mock.patch("broker.farabi_submit.submit_on_page", side_effect=verdicts) as send:
            payloads = prepare_orders([ORDER, dict(ORDER, side="sell")], 2)
            results = [r async for r in submit_batch(payloads, 2)]
        self.assertEqual(opened, [1, 2])
        self.assertEqual([(account, row) for account, row, _ in results], [(1, 1), (1, 2), (2, 1)])
        self.assertEqual([(c.args[0], c.args[1]["orderSide"]) for c in send.await_args_list],
                         [(1, 1), (1, 2), (2, 1)])

    async def test_ambiguous_order_response_is_not_retried(self):
        from broker.farabi_submit import Outcome, prepare_orders, submit_once

        page = SimpleNamespace(
            goto=mock.AsyncMock(),
            evaluate=mock.AsyncMock(return_value={"outcome": "unknown", "status": 200}),
        )
        opened = []

        @contextlib.asynccontextmanager
        async def browser(profile):
            opened.append(profile)
            yield SimpleNamespace(pages=[page])

        with mock.patch("broker.farabi_submit.open_login_browser", browser):
            result = await submit_once(prepare_orders([ORDER], 1)[0], root=Path("/data"))
        self.assertEqual(opened, [Path("/data/.playwright_session_farabi_1")])
        self.assertEqual(page.goto.await_args.args[0], "https://farabixo.irfarabi.com/")
        page.evaluate.assert_awaited_once()
        self.assertEqual(result.outcome, Outcome.UNKNOWN)


@unittest.skipUnless(shutil.which("node"), "Node.js is optional for testing the browser function")
class TestBrowserFunction(unittest.TestCase):
    def _execute(self, responses, *, expires_in=120, origin="https://farabixo.irfarabi.com", options=None):
        from broker.farabi_submit import BROWSER_SUBMIT, browser_arguments, prepare_orders

        harness = """
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const requests = [];
globalThis.location = { origin: input.origin };
globalThis.localStorage = {
  getItem: () => JSON.stringify({ access_token: 'fixture', expires_at: Date.now()/1000 + input.expires_in })
};
globalThis.fetch = async (url, options) => {
  requests.push({ url, method: options.method, headers: options.headers, redirect: options.redirect, body: options.body });
  const reply = input.responses.shift();
  if (!reply) throw new Error('mock transport failure');
  return { status: reply.status, ok: reply.status >= 200 && reply.status < 300, json: async () => reply.body };
};
(async () => {
  const result = await eval(input.script)(input.args);
  console.log(JSON.stringify({ result, requests }));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        check = subprocess.run(
            ["node", "-e", harness], text=True, capture_output=True, timeout=10, check=True,
            input=json.dumps({
                "script": BROWSER_SUBMIT, "args": {**browser_arguments(prepare_orders([ORDER], 1)[0]), **(options or {})},
                "responses": responses, "expires_in": expires_in, "origin": origin,
            }),
        )
        return json.loads(check.stdout)

    def test_preflight_prevents_posts_when_the_session_or_migration_check_fails(self):
        for replies, expiry, origin, methods in (
            ([], -5, "https://farabixo.irfarabi.com", []),
            ([], 120, "https://another.example", []),
            ([{"status": 401}], 120, "https://farabixo.irfarabi.com", ["GET"]),
            ([{"status": 200, "body": {"isMigrated": "false"}}], 120, "https://farabixo.irfarabi.com", ["GET"]),
        ):
            with self.subTest(methods=methods):
                check = self._execute(replies, expires_in=expiry, origin=origin)
                self.assertEqual([request["method"] for request in check["requests"]], methods)
                self.assertNotEqual(check["result"]["outcome"], "acknowledged")

    def test_one_post_uses_the_correct_gateway_and_legacy_header(self):
        for migrated, legacy in ((True, "false"), (False, "true")):
            with self.subTest(migrated=migrated):
                check = self._execute([
                    {"status": 200, "body": {"isMigrated": migrated}},
                    {"status": 200, "body": {"result": {
                        "orderId": "sample", "busyForResponse": False,
                        "ruleAction": None, "ruleConditionMessageList": [],
                    }}},
                ])
                get, post = check["requests"]
                self.assertEqual((get["method"], post["method"]), ("GET", "POST"))
                self.assertEqual(post["url"], "https://gateway.farabixo.com/api/v2/orders")
                self.assertEqual(post["headers"]["legacy"], legacy)
                self.assertEqual(post["redirect"], "error")
                self.assertEqual(check["result"]["outcome"], "acknowledged")
                self.assertEqual(check["result"]["orderId"], "sample")

    def test_status_reads_the_authoritative_order_route_without_posting(self):
        check = self._execute([
            {"status": 200, "body": {"isMigrated": True}},
            {"status": 200, "body": {
                "orderId": "test-id", "orderStateEnglishTitle": "InBook", "executedQuantity": 2,
                "investorTitle": "must not be returned",
            }},
        ], options={"action": "status", "orderId": "test-id"})
        self.assertEqual([r["method"] for r in check["requests"]], ["GET", "GET"])
        self.assertTrue(check["requests"][1]["url"].endswith("/orders/test-id"))
        self.assertEqual(check["result"]["orderState"], "InBook")
        self.assertEqual(check["result"]["executedQuantity"], 2)
        self.assertNotIn("must not be returned", json.dumps(check["result"]))

    def test_cancel_only_posts_for_the_exact_open_order(self):
        order = {"orderId": "test-id", "orderStateEnglishTitle": "InBook",
                 "instrumentIdentification": ORDER["symbolIsin"]}
        for returned, should_cancel in ((order, True), (dict(order, orderId="other"), False),
                                        (dict(order, orderStateEnglishTitle="Executed"), False)):
            with self.subTest(returned=returned):
                result = self._execute([
                    {"status": 200, "body": {"isMigrated": True}}, {"status": 200, "body": returned},
                    {"status": 204},
                ], options={"action": "cancel", "orderId": "test-id"})
                requests = result["requests"]
                self.assertEqual([r["method"] for r in requests], ["GET", "GET"] + (["POST"] if should_cancel else []))
                if should_cancel:
                    self.assertTrue(requests[-1]["url"].endswith("/orders/cancel"))
                    self.assertEqual(json.loads(requests[-1]["body"])["instrumentIdentification"], ORDER["symbolIsin"])
                    self.assertEqual(result["result"]["outcome"], "acknowledged")

    def test_busy_empty_or_unreachable_order_response_is_unknown(self):
        for reply in (
            [],
            [{"status": 200, "body": {}}],
            [{"status": 200, "body": {"result": {"orderId": "sample", "busyForResponse": True}}}],
        ):
            with self.subTest(reply=reply):
                check = self._execute([{"status": 200, "body": {"isMigrated": True}}, *reply])
                self.assertEqual(check["result"]["outcome"], "unknown")
                self.assertEqual([request["method"] for request in check["requests"]], ["GET", "POST"])

    def test_migration_preflight_cannot_send_past_the_deadline(self):
        check = self._execute([{"status": 200, "body": {"isMigrated": True}}], options={"deadline": 1})
        self.assertEqual([r["method"] for r in check["requests"]], ["GET"])
        self.assertEqual(check["result"]["outcome"], "not_sent")
