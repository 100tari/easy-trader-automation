"""Opt-in loopback HTTP test: python -m unittest tests.integration_simulated_broker."""
import threading
import time
import unittest
from unittest.mock import patch

import aiohttp

from race_to_open.config import RunConfig
from race_to_open.runner import run_open_window
from tools.simulated_broker import ORDER_PATH, SimulatedBroker, make_server


class TestSimulatedBrokerHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_real_order_transport_obeys_simulated_broker_pacing(self):
        broker = SimulatedBroker(open_after=0)
        with make_server(broker, 0) as server:
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}{ORDER_PATH}"
                cfg = RunConfig(url=url, order_cap=1, tail_min_seconds=2)
                attempts = []
                async with aiohttp.ClientSession(trust_env=False) as client:
                    async with client.head(url) as resp:
                        self.assertEqual(resp.status, 200)
                    target = time.time() + 0.05
                    # Fail closed even if a regression ignores the configured URL.
                    with patch("broker.orders.order_url", side_effect=AssertionError("Missing loopback URL")):
                        _, accepted = await run_open_window(
                            client, time.time(), target,
                            [{"symbolIsin": "SIM", "symbolName": "Simulated", "quantity": 1, "price": 100}],
                            [{}, {}], config=cfg, log_fn=lambda *args, **kwargs: attempts.append(args),
                        )
                self.assertEqual(accepted, [1, 1])
                self.assertEqual([row[-1] for row in attempts], ["accepted", "accepted"])
                self.assertGreaterEqual(attempts[0][1], target)
            finally:
                server.shutdown()
                worker.join()
