"""栖光生活（LUMIHOME）订单与物流服务的示例 MCP Server（stdio 模式）。

直接复用 ``kf_agent.demo.ecommerce_catalog`` 里的统一业务数据，确保 MCP
工具查到的订单、SKU 库存与物流轨迹和后台数据库 100% 一致。

暴露三个工具：
- ``lookup_order``    按订单号或下单手机号查询订单状态、金额与商品明细
- ``check_inventory`` 按 SKU 查询实时库存、安全库存预警与补货说明
- ``lookup_shipping`` 按订单号查询物流承运商、运单号与最新轨迹

直接运行：``.venv/bin/python examples/mcp-server/server.py``
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from kf_agent.demo.ecommerce_catalog import (
    INVENTORY,
    MCP_SERVER_CODE,
    ORDERS,
    get_inventory_map,
    get_order_map,
)

mcp = FastMCP(MCP_SERVER_CODE)

_ORDERS_BY_NO = get_order_map()
_INVENTORY_BY_SKU = get_inventory_map()


def _serialize_order(order: dict) -> dict:
    return {
        "found": True,
        "orderNo": order["no"],
        "status": order["status"],
        "deliverStatus": order["deliver"],
        "amount": order["amount"],
        "currency": "CNY",
        "phone": order["phone"],
        "items": [
            {
                "sku": it["sku"],
                "title": it["title"],
                "quantity": it["quantity"],
                "unitPrice": it["unit_price"],
                "deliverStatus": it["deliver_status"],
            }
            for it in order["items"]
        ],
        "remark": order["remark"],
    }


@mcp.tool()
def lookup_order(order_no: str) -> dict:
    """按订单号（或下单手机号）查询订单，返回支付状态、实付金额、商品明细与发货状态。"""
    key = (order_no or "").strip().upper()
    if not key:
        return {"found": False, "reason": "empty_query"}

    order = _ORDERS_BY_NO.get(key)
    if order is not None:
        return _serialize_order(order)

    # 兼容客户口头报手机号查单
    digits = "".join(ch for ch in key if ch.isdigit())
    if len(digits) == 11:
        matched = [o for o in ORDERS if o["phone"] == digits]
        if len(matched) == 1:
            return _serialize_order(matched[0])
        if matched:
            return {
                "found": True,
                "matchedBy": "phone",
                "orders": [_serialize_order(o) for o in matched],
            }

    return {"found": False, "reason": "order_not_found", "query": order_no}


@mcp.tool()
def check_inventory(sku: str) -> dict:
    """按 SKU 或商品关键词查询库存，返回可用库存、低库存预警、是否缺货与补货说明。"""
    raw = (sku or "").strip()
    if not raw:
        return {"found": False, "reason": "empty_sku"}

    item = _INVENTORY_BY_SKU.get(raw.upper())
    if item is None:
        # 宽松按商品名称/型号模糊匹配，避免售前询问未带 SKU 编码时查不到
        lowered = raw.lower()
        candidates = [
            it
            for it in INVENTORY
            if lowered in it["title"].lower() or lowered in it["sku"].lower()
        ]
        if len(candidates) == 1:
            item = candidates[0]
        elif candidates:
            return {
                "found": True,
                "matchedMultiple": True,
                "items": [
                    {
                        "sku": it["sku"],
                        "title": it["title"],
                        "price": it["price"],
                        "stock": it["stock"],
                        "safetyStock": it["safety_stock"],
                        "lowStock": 0 < it["stock"] < it["safety_stock"],
                        "outOfStock": it["stock"] <= 0,
                        "warehouse": it["warehouse"],
                        "restockNote": it["restock_note"],
                    }
                    for it in candidates
                ],
            }

    if item is None:
        return {"found": False, "reason": "sku_not_found", "sku": sku}

    return {
        "found": True,
        "sku": item["sku"],
        "title": item["title"],
        "price": item["price"],
        "stock": item["stock"],
        "safetyStock": item["safety_stock"],
        "lowStock": 0 < item["stock"] < item["safety_stock"],
        "outOfStock": item["stock"] <= 0,
        "warehouse": item["warehouse"],
        "restockNote": item["restock_note"],
    }


@mcp.tool()
def lookup_shipping(order_no: str) -> dict:
    """按订单号查询物流轨迹，返回承运商、运单号、当前状态与最新节点明细。"""
    key = (order_no or "").strip().upper()
    order = _ORDERS_BY_NO.get(key)
    if order is None:
        return {"found": False, "reason": "order_not_found", "orderNo": order_no}
    shipment = order["shipping"]
    return {
        "found": True,
        "orderNo": order["no"],
        "orderStatus": order["status"],
        **shipment,
    }


if __name__ == "__main__":
    mcp.run()
