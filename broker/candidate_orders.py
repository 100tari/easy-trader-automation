"""Candidate broker order payloads, for offline previews only."""
from datetime import UTC, datetime


def web_v1(order: dict) -> dict:
    """Tadbir Online Plus day-order body; Mobin uses it for candidate previews."""
    return {
        "IsSymbolCautionAgreement": False,
        "CautionAgreementSelected": False,
        "IsSymbolSepahAgreement": False,
        "SepahAgreementSelected": False,
        "orderCount": order["quantity"],
        "orderPrice": order["price"],
        "FinancialProviderId": 1,
        "minimumQuantity": 0,
        "maxShow": 0,
        "orderId": 0,
        "isin": order["symbolIsin"],
        "orderSide": 65 if order["side"] == 0 else 86,
        "orderValidity": 74,
        "orderValiditydate": None,
        "shortSellIsEnabled": False,
        "shortSellIncentivePercent": 0,
    }


def danayan(order: dict) -> dict:
    return {
        "orderValidityType": 1,
        "orderPaymentGateway": 1,
        "price": order["price"],
        "quantity": order["quantity"],
        "disclosedQuantity": None,
        "isin": order["symbolIsin"],
        "orderSide": 1 if order["side"] == 0 else 2,
    }


def alvand(order: dict) -> dict:
    return {
        "insMaxLcode": order["symbolIsin"],
        "bankAccountId": -1,
        "side": "SIDE_BUY" if order["side"] == 0 else "SIDE_SELL",
        "orderType": "ORDER_TYPE_LIMIT",
        "quantity": order["quantity"],
        "price": order["price"],
        "validityType": "VALIDITY_TYPE_DAY",
        "validityDate": "",
        "coreType": "c",
        "hasUnderCautionAgreement": False,
        "dividedOrder": False,
    }


def bidar(order: dict) -> dict:
    return {
        "type": "LIMIT",
        "quantity": str(order["quantity"]),
        "isin": order["symbolIsin"],
        "validity": "DAY",
        "price": str(order["price"]),
    }


def farabixo(order: dict) -> dict:
    """Regular day order as built by the Farabixo Helium desktop portal."""
    return {
        "orderExecutionType": "Desktop-Helium-Order",
        "instrumentIdentification": order["symbolIsin"],
        "orderSide": 1 if order["side"] == 0 else 2,
        "parentId": 0,
        "investorBourseCodeId": 0,
        "validateAssetOnSell": False,
        "quantity": order["quantity"],
        "price": order["price"],
        "validityDate": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "validityType": 1,
        "deviceType": 1,
        "strategyLegs": None,
    }
