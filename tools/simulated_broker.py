"""Loopback-only EasyTrader simulator; never forwards requests or uses credentials."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from threading import Lock
import time


ORDER_PATH = "/core/api/v2/order"
MAX_BODY_BYTES = 16_384

_ERRORS = {
    13021: ("OrderIntervalError", "Minimum order interval not met"),
    8701: ("SubmissionHoursError", "Outside permitted order-entry hours"),
    11000: ("GroupStateNotAllowError", "Symbol group does not allow order entry"),
    7003: ("PriceIsNotInRangeError", "Price outside simulated band (90–110)"),
}


class SimulatedBroker:
    def __init__(self, *, open_after=5.0, session_after=0.0, min_gap_ms=300.0,
                 clock=time.monotonic):
        if not (all(math.isfinite(x) for x in (session_after, open_after, min_gap_ms))
                and 0 <= session_after <= open_after and min_gap_ms >= 0):
            raise ValueError("Require 0 <= session-after <= open-after and min-gap-ms >= 0")
        self._clock = clock
        start = clock()
        self._session_at = start + session_after
        self._open_at = start + open_after
        self._min_gap = min_gap_ms / 1000
        self._next_slot = start
        self._requests = 0
        self._accepted = 0
        self._lock = Lock()

    def submit(self, payload):
        order = payload.get("order") if isinstance(payload, dict) else None
        if not isinstance(order, dict) or (
            not isinstance(order.get("symbolIsin"), str) or not order["symbolIsin"]
            or type(order.get("quantity")) is not int or order["quantity"] <= 0
            or type(order.get("price")) is not int
        ):
            return 400, {"isSuccessful": False, "message": "Invalid simulated order"}

        with self._lock:
            now = self._clock()
            self._requests += 1
            if now < self._next_slot:
                code = 13021
            else:
                # Model assumption, not a claim about the real OMS: a request
                # admitted past pacing consumes a slot even when rejected later.
                self._next_slot = now + self._min_gap
                if now < self._session_at:
                    code = 8701
                elif now < self._open_at:
                    code = 11000
                elif not 90 <= order["price"] <= 110:
                    code = 7003
                else:
                    self._accepted += 1
                    return 200, {"isSuccessful": True, "id": f"sim-order-{self._accepted}",
                                 "message": "", "omsError": None}
            name, message = _ERRORS[code]
            return 200, {
                "isSuccessful": False, "id": f"sim-request-{self._requests}",
                "message": f"{code}: {message}",
                "omsError": [{"code": code, "name": name, "error": message}],
            }


def make_server(broker, port):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 5

        def _respond(self, status, body):
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if self.path not in (ORDER_PATH, "/health"):
                self._respond(404, {"message": "Not found"})
                return
            self._respond(200, {"simulated": True})

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY_BYTES or self.headers.get("Transfer-Encoding"):
                    raise ValueError
                payload = json.loads(self.rfile.read(size))
            except (ValueError, OSError):
                self.close_connection = True
                self._respond(400, {"isSuccessful": False, "message": "Invalid JSON body"})
                return
            if self.path != ORDER_PATH:
                self._respond(404, {"message": "Not found"})
                return
            self._respond(*broker.submit(payload))

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8008)
    parser.add_argument("--open-after", type=float, default=5.0, help="Symbol opening, seconds after startup")
    parser.add_argument("--session-after", type=float, default=0.0, help="Session opening, seconds after startup")
    parser.add_argument("--min-gap-ms", type=float, default=300.0, help="Simulated global admission gap")
    args = parser.parse_args()
    try:
        broker = SimulatedBroker(open_after=args.open_after, session_after=args.session_after,
                                 min_gap_ms=args.min_gap_ms)
    except ValueError as e:
        parser.error(str(e))
    with make_server(broker, args.port) as server:
        print(f"SIMULATED broker: http://127.0.0.1:{server.server_port}{ORDER_PATH}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
