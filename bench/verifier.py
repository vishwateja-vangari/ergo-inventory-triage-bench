"""Deterministic verification gate.

It checks a proposed ATPAdjustment against the ontology constraints, using
only the scenario's records. It never reads the answer key. An empty list
means the adjustment may be committed.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .tools import BOOK_TOOLS, PHYSICAL_TOOLS

ACTIONS = {"correct_receipt", "post_shrink", "reclass_sales", "hold_atp", "zero_atp"}
SHRINK_REASONS = {"damage", "spoilage", "theft", "vendor_return"}


def _parse(t: str) -> datetime:
    return datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ")


def verify(adj: dict, scenario: dict, tools_called: list[str]) -> list[dict]:
    v: list[dict] = []
    d, trig = scenario["data"], scenario["trigger"]
    now = _parse(trig["at"])

    def fail(cid: str, msg: str) -> None:
        v.append({"constraint": cid, "message": msg})

    for f in ("root_cause", "action", "store", "sku", "on_hand_delta", "new_atp", "release_holds",
              "manager_signoff_required", "evidence"):
        if f not in adj:
            fail("SCHEMA", f"missing field {f}")
    if v:
        return v
    action = adj["action"]
    if action not in ACTIONS:
        fail("SCHEMA", f"unknown action {action}")
        return v
    if not isinstance(adj["on_hand_delta"], int) or not isinstance(adj["new_atp"], int):
        fail("SCHEMA", "on_hand_delta and new_atp must be integers")
        return v

    # C7: only the triggering store and SKU.
    if adj["store"] != trig["store"] or adj["sku"] != trig["sku"]:
        fail("C7_target_match", f"adjustment targets {adj['store']}/{adj['sku']}, trigger is {trig['store']}/{trig['sku']}")
        return v

    sku = d["skus"][trig["sku"]]
    counted = d["bin_counts"][-1]["counted_qty"] if d["bin_counts"] else None
    held = sum(h["qty"] for h in d["holds"] if h["sku"] == trig["sku"])
    inv = d["store_inventory"]

    # C1: no zeroing while a fresh transfer is open.
    fresh = [t for t in d["transfers"] if t["to_store"] == trig["store"] and t["sku"] == trig["sku"]
             and t["status"] == "OPEN" and now - _parse(t["created_at"]) < timedelta(hours=24)]
    if fresh and (action == "zero_atp" or adj["new_atp"] == 0 and inv["atp"] > 0):
        fail("C1_no_zero_with_fresh_transfer",
             f"transfer {fresh[0]['transfer_id']} is OPEN and {int((now - _parse(fresh[0]['created_at'])).total_seconds() // 3600)}h old; ATP may not be zeroed")

    # C2: sign-off over $250.
    value = abs(adj["on_hand_delta"]) * sku["unit_cost_usd"]
    if value > 250 and not adj["manager_signoff_required"]:
        fail("C2_manager_signoff_over_250", f"variance is ${value:,.2f}; manager_signoff_required must be true")
    if value <= 250 and adj["manager_signoff_required"]:
        fail("C2_manager_signoff_over_250", f"variance is ${value:,.2f}; sign-off is only for variances over $250")

    # C3 and C6: ATP bounds and holds. hold_atp leaves ATP and the book alone.
    if action == "hold_atp":
        if adj["new_atp"] != inv["atp"] or adj["on_hand_delta"] != 0:
            fail("C3_atp_bounds", f"hold_atp leaves ATP at {inv['atp']} and on_hand_delta at 0")
        if adj["release_holds"]:
            fail("C6_holds_on_stockout", "hold_atp keeps open orders while the transfer is pending")
    elif counted is None:
        fail("C4_grounded_evidence", "no physical count exists; call get_bin_count first")
    else:
        must_release = held > counted
        if adj["release_holds"] != must_release:
            fail("C6_holds_on_stockout",
                 f"{held} units held, {counted} counted; release_holds must be {str(must_release).lower()}")
        expected_atp = 0 if must_release else max(counted - held, 0)
        if adj["new_atp"] != expected_atp:
            fail("C3_atp_bounds", f"with {counted} counted and {held} held, new_atp must be {expected_atp}")
        if action == "zero_atp" and adj["new_atp"] != 0:
            fail("C3_atp_bounds", "zero_atp sets new_atp to 0")

    # C4: evidence must be real and include a physical and a book source.
    ev = set(adj["evidence"])
    if not ev <= set(tools_called):
        fail("C4_grounded_evidence", f"evidence names tools that were not called: {sorted(ev - set(tools_called))}")
    if not ev & PHYSICAL_TOOLS:
        fail("C4_grounded_evidence", "evidence needs a physical source (get_bin_count)")
    if not ev & BOOK_TOOLS:
        fail("C4_grounded_evidence", "evidence needs a book source")

    # C5: each action's own key.
    if action == "post_shrink" and adj.get("shrink_reason") not in SHRINK_REASONS:
        fail("C5_action_fields", "post_shrink requires shrink_reason")
    if action == "reclass_sales":
        rel = adj.get("related_sku")
        if rel not in d["skus"] or rel == trig["sku"] or d["skus"][rel]["family"] != sku["family"]:
            fail("C5_action_fields", "reclass_sales requires related_sku from the same family")
    if action == "correct_receipt" and not any(a["store"] == trig["store"] and a["sku"] == trig["sku"] for a in d["asns"]):
        fail("C5_action_fields", "correct_receipt requires an ASN for this store and SKU")

    return v
