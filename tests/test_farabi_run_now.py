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
                mock.patch("broker.farabi_submit.submit_once", new_callable=mock.AsyncMock) as submit, \
                contextlib.redirect_stdout(output):
            submit.return_value = Submission(Outcome.ACKNOWLEDGED, 200)
            await cli.main(["--now"])
        mofid.assert_not_called()
        burst.assert_not_called()
        submit.assert_awaited_once()
        self.assertEqual(submit.await_args.args[0]["instrumentIdentification"], ORDER["symbolIsin"])
        self.assertIn("acknowledged", output.getvalue().lower())

    async def test_farabi_scheduled_run_remains_unavailable(self):
        with mock.patch("race_to_open.config.load_env"), mock.patch.object(cli, "acquire_tokens") as mofid:
            with self.assertRaisesRegex(SystemExit, "scheduled"):
                await cli.main(["--broker", "farabi"])
        mofid.assert_not_called()

    def test_immediate_order_requires_one_account_and_one_order(self):
        from broker.farabi_submit import prepare_order

        for orders, accounts, message in (
            ([ORDER], 2, "one account"),
            ([ORDER, ORDER], 1, "one order"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                prepare_order(orders, accounts)

    def test_live_sell_uses_the_same_portal_order_shape_as_the_preview(self):
        from broker.farabi_submit import prepare_order

        payload = prepare_order([dict(ORDER, side="sell")], 1)
        self.assertEqual(payload["orderSide"], 2)
        self.assertIs(payload["validateAssetOnSell"], False)


class TestFarabiBrowser(unittest.IsolatedAsyncioTestCase):
    async def test_ambiguous_order_response_is_not_retried(self):
        from broker.farabi_submit import Outcome, prepare_order, submit_once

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
            result = await submit_once(prepare_order([ORDER], 1), root=Path("/data"))
        self.assertEqual(opened, [Path("/data/.playwright_session_farabi_1")])
        self.assertEqual(page.goto.await_args.args[0], "https://farabixo.irfarabi.com/")
        page.evaluate.assert_awaited_once()
        self.assertEqual(result.outcome, Outcome.UNKNOWN)


@unittest.skipUnless(shutil.which("node"), "Node.js is optional for testing the browser function")
class TestBrowserFunction(unittest.TestCase):
    def _execute(self, responses, *, expires_in=120, origin="https://farabixo.irfarabi.com"):
        from broker.farabi_submit import BROWSER_SUBMIT, browser_arguments, prepare_order

        harness = """
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const requests = [];
globalThis.location = { origin: input.origin };
globalThis.localStorage = {
  getItem: () => JSON.stringify({ access_token: 'fixture', expires_at: Date.now()/1000 + input.expires_in })
};
globalThis.fetch = async (url, options) => {
  requests.push({ url, method: options.method, headers: options.headers, redirect: options.redirect });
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
                "script": BROWSER_SUBMIT, "args": browser_arguments(prepare_order([ORDER], 1)),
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
