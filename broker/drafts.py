"""F2: draft staging + atomic batch order placement.

Verified live EasyTrader:
- drafts: easy/api/draft  GET / POST {draft} / PUT {draft} / DELETE draft/{id} / DELETE draft/batch
- draft orderModelType=2; MaxDraftsCount=50; create success requires truthy id
- atomic burst: POST core/api/order/batchCreate
  {"draftIds": [...], "removeDraftAfterCreate": bool, "orderFrom": 34}
  (atomicity + per-order result shape parked P4)
"""
import aiohttp

from broker.orders import CORE_API_DEFAULT, ORDER_FROM_DESKTOP, classify_response

DRAFT_ORDER_MODEL_TYPE = 2
MAX_DRAFTS_COUNT = 50

EASY_API_DEFAULT = "https://api-mts.orbis.easytrader.ir/easy/api"


def _draft_body(order_spec):
    body = dict(order_spec)
    body["orderModelType"] = DRAFT_ORDER_MODEL_TYPE
    return body


async def list_drafts(session, headers, easy_url=EASY_API_DEFAULT, timeout=4.0):
    async with session.get(easy_url + "/draft", headers=headers, timeout=timeout) as resp:
        data = await resp.json()
    return list(data or []) if isinstance(data, list) else []


async def create_draft(session, order_spec, headers, easy_url=EASY_API_DEFAULT, timeout=4.0):
    """POST easy/api/draft {"draft": ...}; returns (status, data)."""
    async with session.post(easy_url + "/draft", json={"draft": _draft_body(order_spec)}, headers=headers, timeout=timeout) as resp:
        try:
            data = await resp.json()
        except (aiohttp.ContentTypeError, ValueError):
            data = {}
        return resp.status, data


async def update_draft(session, order_spec, headers, easy_url=EASY_API_DEFAULT, timeout=4.0):
    async with session.put(easy_url + "/draft", json={"draft": _draft_body(order_spec)}, headers=headers, timeout=timeout) as resp:
        try:
            data = await resp.json()
        except (aiohttp.ContentTypeError, ValueError):
            data = {}
        return resp.status, data


async def delete_draft(session, draft_id, headers, easy_url=EASY_API_DEFAULT, timeout=4.0):
    async with session.delete(easy_url + "/draft/" + str(draft_id), headers=headers, timeout=timeout) as resp:
        try:
            data = await resp.json()
        except (aiohttp.ContentTypeError, ValueError):
            data = {}
        return resp.status, data


async def batch_delete_drafts(session, draft_ids, headers, easy_url=EASY_API_DEFAULT, timeout=4.0):
    """DELETE easy/api/draft/batch body {"draftIds": [...]}."""
    async with session.delete(easy_url + "/draft/batch", json={"draftIds": list(draft_ids)}, headers=headers, timeout=timeout) as resp:
        try:
            data = await resp.json()
        except (aiohttp.ContentTypeError, ValueError):
            data = {}
        return resp.status, data


async def stage_drafts(session, order_specs, headers, easy_url=EASY_API_DEFAULT, timeout=4.0):
    """Create one draft per order; returns list of draft ids (skips failures, order preserved).

    MaxDraftsCount=50 enforced by broker; caller chunks beyond that.
    """
    draft_ids = []
    for spec in order_specs:
        status, data = await create_draft(session, spec, headers, easy_url=easy_url, timeout=timeout)
        did = data.get("id") if isinstance(data, dict) else None
        if did:
            draft_ids.append(did)
    return draft_ids


async def batch_create_orders(
    session,
    draft_ids,
    headers,
    remove_draft_after_create=True,
    order_from=ORDER_FROM_DESKTOP,
    core_url=CORE_API_DEFAULT,
    timeout=4.0,
):
    """Single atomic burst: POST core/api/order/batchCreate. Returns (status, data, verdict)."""
    ids = [d for d in draft_ids if d]
    if not ids:
        return None, None, "unknown"
    if len(ids) > MAX_DRAFTS_COUNT:
        raise ValueError(f"batchCreate accepts at most {MAX_DRAFTS_COUNT} drafts, got {len(ids)}")
    payload = {
        "draftIds": ids,
        "removeDraftAfterCreate": bool(remove_draft_after_create),
        "orderFrom": order_from,
    }
    try:
        async with session.post(core_url + "/order/batchCreate", json=payload, headers=headers, timeout=timeout) as resp:
            try:
                data = await resp.json()
            except (aiohttp.ContentTypeError, ValueError):
                data = await resp.text()
            status = resp.status
    except Exception as e:
        return None, str(e), "network_error"
    return status, data, classify_response(status, data)
