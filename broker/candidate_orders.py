"""Order payloads described by Sarkhati, for offline previews only."""


def web_v1(order: dict) -> dict:
    """BMI and Ordibehesht use the same documented Web/V1 order body."""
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
