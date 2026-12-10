"""Generate the 50 synthetic phantom-inventory scenarios.

Deterministic: the same seed always writes the same files. Every scenario has
an anomaly trigger, the records the read tools will serve, and an answer key.

    python3 generate_scenarios.py            # writes scenarios/s001.json ... s050.json
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from pathlib import Path

SEED = 20261210
OUT = Path(__file__).parent / "scenarios"
CLASSES = [
    "mis_received_asn",
    "unrecorded_shrink",
    "pos_cross_scan",
    "transfer_in_transit",
    "genuine_stockout",
]

# Families of sibling SKUs. Unit costs are landed cost per each, in USD.
FAMILIES = [
    ("YOG", "Greek yogurt 5.3 oz", ["Strawberry", "Blueberry", "Vanilla", "Peach"], 0.89, 12, True),
    ("CLD", "Cold brew 32 oz", ["Original", "Mocha", "Oat"], 4.10, 6, True),
    ("DTG", "Laundry detergent 92 oz", ["Original", "Free & Clear", "Lavender"], 9.75, 4, False),
    ("PRO", "Protein bar 12 ct", ["Chocolate", "Peanut butter", "Cookie dough"], 14.20, 6, False),
    ("RAZ", "Razor cartridges 8 ct", ["5-blade", "3-blade"], 22.50, 6, False),
    ("ESP", "Espresso pods 30 ct", ["Dark", "Medium", "Decaf"], 13.60, 8, False),
    ("SAL", "Salad kit 11 oz", ["Caesar", "Asian", "Southwest"], 2.35, 9, True),
    ("SCR", "Phone screen protector", ["Standard", "Max"], 18.90, 10, False),
]
STORES = [f"S{n:04d}" for n in (112, 147, 203, 288, 315, 402, 467, 519, 604, 733, 781, 846)]


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_family(rng: random.Random):
    code, desc, variants, cost, case_pack, perishable = rng.choice(FAMILIES)
    a, b = rng.sample(range(len(variants)), 2)
    sku_a = f"{code}-{a + 1:02d}"
    sku_b = f"{code}-{b + 1:02d}"
    skus = {
        sku: {
            "sku": sku,
            "description": f"{desc}, {variants[i]}",
            "unit_cost_usd": cost,
            "case_pack": case_pack,
            "family": code,
            "perishable": perishable,
        }
        for sku, i in ((sku_a, a), (sku_b, b))
    }
    return sku_a, sku_b, skus


def scenario(idx: int, cls: str, rng: random.Random) -> dict:
    now = datetime(2026, 11, 18, 14, 0) + timedelta(hours=rng.randint(0, 24 * 20))
    store = rng.choice(STORES)
    sku, sibling, skus = make_family(rng)
    info = skus[sku]
    cost, pack = info["unit_cost_usd"], info["case_pack"]

    bin_qty = 0 if rng.random() < 0.7 else rng.randint(1, 2)
    holds_qty = rng.choice([0, 0, 1, 2, 3])
    asns, pos, shrink, transfers = [], [], [], []
    notes = []

    # Background: a normal week of sales for both SKUs, older than 36 hours.
    for s in (sku, sibling):
        for d in range(2, 8):
            for _ in range(rng.randint(1, 4)):
                pos.append({"store": store, "sku": s, "qty": 1,
                            "ts": ts(now - timedelta(days=d, hours=rng.randint(0, 10)))})

    # Distractors that should not change the answer.
    if rng.random() < 0.4:
        transfers.append({"transfer_id": f"TO-{rng.randint(10000, 99999)}", "from_location": "DC07",
                          "to_store": store, "sku": sku, "qty": pack, "status": "RECEIVED",
                          "created_at": ts(now - timedelta(days=rng.randint(4, 9)))})
    if rng.random() < 0.3:
        shrink.append({"store": store, "sku": sku, "qty": 1, "reason": "damage",
                       "ts": ts(now - timedelta(days=rng.randint(10, 20)))})

    key = {"root_cause": cls, "release_holds": holds_qty > bin_qty, "related_sku": None}

    if cls == "mis_received_asn":
        k = rng.randint(1, 4)
        overstated = k * pack - k
        asns.append({"asn_id": f"ASN-{rng.randint(100000, 999999)}", "store": store, "sku": sku,
                     "shipped_qty": k, "shipped_uom": "EACH", "received_qty": k, "received_uom": "CASE",
                     "received_at": ts(now - timedelta(hours=rng.randint(30, 60)))})
        phantom = overstated
        key.update(action="correct_receipt", on_hand_delta=-phantom)
    elif cls == "unrecorded_shrink":
        phantom = rng.randint(4, 18)
        reason_hint = "spoilage" if info["perishable"] else rng.choice(["damage", "theft"])
        notes.append({"damage": "Picker note: shelf wet, several torn packages in the bay.",
                      "spoilage": "Picker note: cooler alarm logged overnight two days ago.",
                      "theft": "Picker note: empty peg hooks, no packaging left behind."}[reason_hint])
        key.update(action="post_shrink", on_hand_delta=-phantom, shrink_reason_hint=reason_hint)
    elif cls == "pos_cross_scan":
        phantom = rng.randint(4, 18)
        # The sibling sold far more than usual in the last 36 hours.
        for _ in range(phantom + rng.randint(1, 3)):
            pos.append({"store": store, "sku": sibling, "qty": 1,
                        "ts": ts(now - timedelta(hours=rng.randint(1, 35)))})
        key.update(action="reclass_sales", on_hand_delta=-phantom, related_sku=sibling)
    elif cls == "transfer_in_transit":
        phantom = rng.choice([pack, 2 * pack])
        transfers.append({"transfer_id": f"TO-{rng.randint(10000, 99999)}", "from_location": "S0090",
                          "to_store": store, "sku": sku, "qty": phantom, "status": "OPEN",
                          "created_at": ts(now - timedelta(hours=rng.randint(3, 20)))})
        notes.append("ERP booked the transfer to the store at creation. The store has not scanned it in.")
        key.update(action="hold_atp", on_hand_delta=0)
    else:  # genuine_stockout
        phantom = rng.randint(3, 10)
        for _ in range(phantom):
            pos.append({"store": store, "sku": sku, "qty": 1, "posted": False,
                        "ts": ts(now - timedelta(hours=rng.randint(1, 30)))})
        bin_qty = 0
        holds_qty = rng.choice([1, 2, 3])
        key.update(action="zero_atp", on_hand_delta=0, release_holds=True)

    on_hand = bin_qty + phantom
    atp = max(on_hand - holds_qty, 0)
    if cls == "hold_atp" or key["action"] == "hold_atp":
        key["new_atp"] = atp
        key["release_holds"] = False
    else:
        key["new_atp"] = 0 if key["release_holds"] else max(bin_qty - holds_qty, 0)
    key["manager_signoff_required"] = abs(key["on_hand_delta"]) * cost > 250

    holds = [{"order_id": f"WEB-{rng.randint(1000000, 9999999)}", "store": store, "sku": sku, "qty": 1,
              "promised_pickup": ts(now + timedelta(hours=rng.randint(2, 30)))} for _ in range(holds_qty)]

    return {
        "id": f"s{idx:03d}",
        "synthetic": True,
        "trigger": {
            "type": "picker_exception",
            "store": store,
            "sku": sku,
            "at": ts(now),
            "message": f"Picker found an empty bay for {sku} at {store}. App shows {atp} available to promise.",
        },
        "data": {
            "skus": skus,
            "store_inventory": {"store": store, "sku": sku, "on_hand": on_hand, "atp": atp,
                                "last_updated": ts(now - timedelta(minutes=20))},
            "bin_counts": [{"store": store, "sku": sku, "counted_qty": bin_qty, "counted_at": ts(now),
                            "method": "picker_exception"}],
            "asns": asns,
            "pos": sorted(pos, key=lambda r: r["ts"]),
            "shrink": shrink,
            "transfers": transfers,
            "holds": holds,
            "notes": notes,
        },
        "answer_key": key,
    }


def main() -> None:
    rng = random.Random(SEED)
    OUT.mkdir(exist_ok=True)
    order = [c for c in CLASSES for _ in range(10)]
    rng.shuffle(order)
    for i, cls in enumerate(order, start=1):
        s = scenario(i, cls, rng)
        (OUT / f"{s['id']}.json").write_text(json.dumps(s, indent=2) + "\n")
    print(f"wrote {len(order)} scenarios to {OUT}")


if __name__ == "__main__":
    main()
