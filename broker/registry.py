"""Broker selection and credential-free order previews."""
from collections.abc import Callable
from dataclasses import dataclass

from broker import candidate_orders
from broker.orders import ORDER_URL_DEFAULT, make_order_payload

DEFAULT_BROKER = "mofid"
FARABI_BROKER = "farabi"


@dataclass(frozen=True)
class Broker:
    id: str
    name: str
    portal_url: str
    order_url: str
    build_payload: Callable[[dict], dict]
    preview_sell: bool = True

    @property
    def supports_live_orders(self) -> bool:
        # Only EasyTrader uses the scheduled/rate-shaped live runner.
        return self.id == DEFAULT_BROKER

    @property
    def supports_run_now(self) -> bool:
        return self.supports_live_orders or self.id == FARABI_BROKER

    @property
    def supports_scheduled_run(self) -> bool:
        return self.supports_run_now

    def resolve_order_url(self, legacy_url: str | None) -> str:
        """The existing URL override belongs only to the Mofid integration."""
        return legacy_url if self.id == DEFAULT_BROKER and legacy_url is not None else self.order_url

    def preview_payload(self, order: dict) -> dict:
        """Validate canonical order fields before building the broker's JSON."""
        if not isinstance(order, dict):
            raise ValueError("Each order must be an object.")
        isin = order.get("symbolIsin")
        if not isinstance(isin, str) or not isin.strip():
            raise ValueError("Preview requires an explicit symbolIsin; it does not look up symbols.")
        price = order.get("price")
        if type(price) is float and price.is_integer():
            price = int(price)  # The desktop price widget returns a float.
        if type(price) is not int or price <= 0:
            raise ValueError("Preview requires an explicit positive whole-rial price.")
        quantity = order.get("quantity")
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("Preview requires an explicit positive integer quantity.")
        side = order.get("side", 0)
        if isinstance(side, str):
            side = {"buy": 0, "sell": 1}.get(side.lower())
        if type(side) is not int or side not in (0, 1):
            raise ValueError("Order side must be buy (0) or sell (1).")
        if side == 1 and not self.preview_sell:
            raise ValueError(f"{self.name}: no verified candidate sell route.")
        if self.supports_live_orders:
            if not order.get("symbolName"):
                raise ValueError("EasyTrader preview requires an explicit symbolName.")
        elif order.get("validityType", 0) != 0 or order.get("validityDate"):
            raise ValueError(f"{self.name}: only day orders are available in preview.")
        return self.build_payload(dict(order, price=price, side=side))


def _mofid_payload(order: dict) -> dict:
    return {"order": make_order_payload(order)}


BROKERS = {
    broker.id: broker for broker in (
        Broker(DEFAULT_BROKER, "Mofid (EasyTrader)", "https://d.easytrader.ir/", ORDER_URL_DEFAULT,
               _mofid_payload),
        Broker("bmi", "BMI Bourse", "https://online.bmibourse.ir",
               "https://api2.bmibourse.ir/Web/V1/Order/Post", candidate_orders.web_v1),
        Broker("danayan", "Danayan", "https://trader.danayan.broker",
               "https://otapi.danayan.broker/api/v1/TseOms/RegisterOrder", candidate_orders.danayan),
        Broker("ordibehesht", "Ordibehesht", "https://online.oibourse.ir",
               "https://api.oibourse.ir/Web/V1/Order/Post", candidate_orders.web_v1),
        Broker("alvand", "Alvand", "https://arzeshafarin.exirbroker.com",
               "https://arzeshafarin.exirbroker.com/api/v1/order", candidate_orders.alvand),
        Broker("bidar", "Bidar Trader", "https://bidartrader.ir",
               "https://api.bidartrader.ir/trader/v1/order/buy", candidate_orders.bidar,
               preview_sell=False),
        Broker(FARABI_BROKER, "Farabi (Farabixo)", "https://farabixo.irfarabi.com/",
               "https://gateway.farabixo.com/api/v2/orders", candidate_orders.farabixo),
        Broker("mobin", "Mobin Sarmaye (Online Plus)", "https://online.mobinsb.ir/",
               "https://api3.mobinsb.ir/Web/V1/Order/Post", candidate_orders.web_v1),
    )
}


def get_broker(broker_id: str | None = None) -> Broker:
    """Default only when unset; typos must never redirect a live run."""
    if broker_id is None:
        broker_id = DEFAULT_BROKER
    try:
        return BROKERS[broker_id]
    except KeyError:
        raise ValueError(f"Unknown broker {broker_id!r}. Choose from: {', '.join(BROKERS)}.") from None
