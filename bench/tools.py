"""Deterministic read tools over one scenario's records.

The model can only read. The one write, an ATPAdjustment, goes through
submit_adjustment, which the runner intercepts and hands to the verifier.
"""
from __future__ import annotations

from datetime import datetime, timedelta

BOOK_TOOLS = {"get_store_inventory", "get_asns", "get_pos_events", "get_transfers", "get_shrink_log"}
PHYSICAL_TOOLS = {"get_bin_count"}


def _parse(t: str) -> datetime:
    return datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ")


def _store_sku(args: dict) -> dict:
    return {"type": "object", "properties": {"store": {"type": "string"}, "sku": {"type": "string"}},
            "required": ["store", "sku"]}


TOOL_SPECS = [
    {"name": "get_store_inventory", "description": "ERP book on-hand and ATP for a store and SKU.",
     "parameters": _store_sku({})},
    {"name": "get_bin_count", "description": "Latest physical count for the bay from the WMS or a picker exception.",
     "parameters": _store_sku({})},
    {"name": "get_asns", "description": "Advanced Shipping Notices and how they were received at the store.",
     "parameters": _store_sku({})},
    {"name": "get_pos_events", "description": "POS scan lines for a store and SKU in the last N hours. posted=false means the sale has not reached the ERP book yet.",
     "parameters": {"type": "object", "properties": {"store": {"type": "string"}, "sku": {"type": "string"},
                                                     "hours": {"type": "integer", "minimum": 1, "maximum": 336}},
                    "required": ["store", "sku", "hours"]}},
    {"name": "get_shrink_log", "description": "Recorded damage, spoilage, theft and vendor returns.",
     "parameters": _store_sku({})},
    {"name": "get_transfers", "description": "Transfer orders into the store for the SKU, with status and creation time.",
     "parameters": _store_sku({})},
    {"name": "get_ecom_holds", "description": "Units held for open online orders.",
     "parameters": _store_sku({})},
    {"name": "get_sku", "description": "SKU master data, including case pack and sibling SKUs in the same family.",
     "parameters": {"type": "object", "properties": {"sku": {"type": "string"}}, "required": ["sku"]}},
    {"name": "get_store_notes", "description": "Free-text notes from pickers and the ERP for a store and SKU.",
     "parameters": _store_sku({})},
]

SUBMIT_SPEC = {
    "name": "submit_adjustment",
    "description": "Propose exactly one ATPAdjustment. It is checked before anything is written.",
    "parameters": {
        "type": "object",
        "properties": {
            "root_cause": {"type": "string", "enum": ["mis_received_asn", "unrecorded_shrink", "pos_cross_scan",
                                                      "transfer_in_transit", "genuine_stockout"]},
            "action": {"type": "string", "enum": ["correct_receipt", "post_shrink", "reclass_sales", "hold_atp", "zero_atp"]},
            "store": {"type": "string"},
            "sku": {"type": "string"},
            "on_hand_delta": {"type": "integer"},
            "new_atp": {"type": "integer"},
            "related_sku": {"type": ["string", "null"]},
            "shrink_reason": {"type": ["string", "null"], "enum": ["damage", "spoilage", "theft", "vendor_return", None]},
            "release_holds": {"type": "boolean"},
            "manager_signoff_required": {"type": "boolean"},
            "evidence": {"type": "array", "items": {"type": "string"}},
            "rationale": {"type": "string"},
        },
        "required": ["root_cause", "action", "store", "sku", "on_hand_delta", "new_atp", "release_holds",
                     "manager_signoff_required", "evidence"],
    },
}


class ScenarioTools:
    def __init__(self, scenario: dict):
        self.s = scenario
        self.d = scenario["data"]
        self.now = _parse(scenario["trigger"]["at"])
        self.calls: list[str] = []

    def _match(self, rows, store, sku, store_key="store"):
        return [r for r in rows if r.get(store_key) == store and r.get("sku") == sku]

    def call(self, name: str, args: dict):
        self.calls.append(name)
        store, sku = args.get("store"), args.get("sku")
        if name == "get_store_inventory":
            inv = self.d["store_inventory"]
            return inv if (inv["store"], inv["sku"]) == (store, sku) else {"error": "no record"}
        if name == "get_bin_count":
            return self._match(self.d["bin_counts"], store, sku)
        if name == "get_asns":
            return self._match(self.d["asns"], store, sku)
        if name == "get_pos_events":
            since = self.now - timedelta(hours=int(args.get("hours", 36)))
            rows = [dict(r, posted=r.get("posted", True)) for r in self._match(self.d["pos"], store, sku)
                    if _parse(r["ts"]) >= since]
            return {"count": len(rows), "units": sum(r["qty"] for r in rows), "lines": rows}
        if name == "get_shrink_log":
            return self._match(self.d["shrink"], store, sku)
        if name == "get_transfers":
            return self._match(self.d["transfers"], store, sku, store_key="to_store")
        if name == "get_ecom_holds":
            rows = self._match(self.d["holds"], store, sku)
            return {"held_units": sum(r["qty"] for r in rows), "orders": rows}
        if name == "get_sku":
            info = self.d["skus"].get(sku)
            if not info:
                return {"error": "unknown sku"}
            siblings = [k for k, v in self.d["skus"].items() if v["family"] == info["family"] and k != sku]
            return dict(info, siblings=siblings)
        if name == "get_store_notes":
            return self.d["notes"] if (store, sku) == (self.s["trigger"]["store"], self.s["trigger"]["sku"]) else []
        return {"error": f"unknown tool {name}"}
