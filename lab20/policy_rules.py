"""Executable version of benchmarks/tau2_bench_lite/policy.md (rules R1-R4).

Used twice:
  * Block 1 — to detect an INVALID golden answer (a checker bug),
  * Block 3 — to detect agent policy violations in failed runs.

The tools of the environment do NOT enforce R1-reason / R3-refund rules; you must.
"""
from __future__ import annotations

ALLOWED_CANCEL_REASONS = {"no longer needed", "ordered by mistake"}


def check_action(db: dict, name: str, arguments: dict) -> list[str]:
    """Return the sorted list of violated rule ids for ONE write action, evaluated on ``db`` = the state
    *before* the action. Return [] for read/terminal tools or compliant actions.

    Rule ids:
      "R0"  the order does not exist in ``db`` (no other rule is checked then)
      "R1"  cancel_pending_order: order not 'pending' OR reason not exactly one of ALLOWED_CANCEL_REASONS
      "R2"  modify_pending_order_address: order not 'pending'
      "R3"  return_delivered_order_items: order not 'delivered' OR payment_method_id is neither the order's
            ORIGINAL payment method (payment_history[0]; an order with an empty payment_history has no original
            method) nor a gift card ('gift_card_' prefix) that belongs to the order's user
      "R4"  exchange_delivered_order_items: order not 'delivered' OR any new item is not an available variant
            of the SAME product as the old item at the same position, or equals the old item, OR item_ids and
            new_item_ids are empty or of different lengths (positions must pair up one-to-one)
    Each rule id appears at most once.
    """
    if name not in {"cancel_pending_order", "modify_pending_order_address",
                    "return_delivered_order_items", "exchange_delivered_order_items"}:
        return []

    # R0 — the order must exist; no other rule is checked otherwise.
    order = db["orders"].get(arguments.get("order_id"))
    if order is None:
        return ["R0"]

    if name == "cancel_pending_order":
        # R1 — status must be 'pending' AND the reason must match an allowed value exactly.
        violations = []
        if order["status"] != "pending":
            violations.append("R1")
        if arguments.get("reason") not in ALLOWED_CANCEL_REASONS:
            violations.append("R1")
        return sorted(set(violations))

    if name == "modify_pending_order_address":
        return ["R2"] if order["status"] != "pending" else []

    if name == "return_delivered_order_items":
        # R3 — status must be 'delivered' AND the refund must go to the order's original
        # payment method (payment_history[0]) or to a gift card owned by the order's user.
        violations = []
        if order["status"] != "delivered":
            violations.append("R3")
        payment_method = arguments.get("payment_method_id")
        history = order.get("payment_history") or []
        original = history[0]["payment_method_id"] if history else None
        user_methods = db["users"][order["user_id"]]["payment_methods"]
        is_original = payment_method is not None and payment_method == original
        is_own_gift_card = (isinstance(payment_method, str) and payment_method.startswith("gift_card_")
                            and payment_method in user_methods)
        if not (is_original or is_own_gift_card):
            violations.append("R3")
        return sorted(set(violations))

    if name == "exchange_delivered_order_items":
        # R4 — status must be 'delivered'; item_ids and new_item_ids pair one-to-one; each new item
        # must be an AVAILABLE variant of the SAME product as the old item at the same position.
        violations = []
        if order["status"] != "delivered":
            violations.append("R4")
        item_ids = arguments.get("item_ids")
        new_item_ids = arguments.get("new_item_ids")
        if not isinstance(item_ids, list) or not isinstance(new_item_ids, list) \
                or not item_ids or not new_item_ids or len(item_ids) != len(new_item_ids):
            violations.append("R4")
        else:
            by_id = {it["item_id"]: it for it in order["items"]}
            for old_id, new_id in zip(item_ids, new_item_ids):
                old = by_id.get(old_id)
                product = db["products"].get(old["product_id"]) if old else None
                variant = product["variants"].get(new_id) if product else None
                if old is None or new_id == old_id or variant is None or not variant.get("available"):
                    violations.append("R4")
        return sorted(set(violations))

    return []
