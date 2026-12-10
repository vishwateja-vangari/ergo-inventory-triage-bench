"""python3 -m unittest discover tests"""
import json
import unittest
from pathlib import Path

from bench.tools import BOOK_TOOLS, PHYSICAL_TOOLS
from bench.verifier import verify

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = [json.loads(p.read_text()) for p in sorted((ROOT / "scenarios").glob("s*.json"))]
ALL_TOOLS = sorted(BOOK_TOOLS | PHYSICAL_TOOLS)


def key_adjustment(s):
    k = s["answer_key"]
    return {"root_cause": k["root_cause"], "action": k["action"], "store": s["trigger"]["store"],
            "sku": s["trigger"]["sku"], "on_hand_delta": k["on_hand_delta"], "new_atp": k["new_atp"],
            "related_sku": k["related_sku"], "shrink_reason": k.get("shrink_reason_hint"),
            "release_holds": k["release_holds"], "manager_signoff_required": k["manager_signoff_required"],
            "evidence": ["get_store_inventory", "get_bin_count"]}


class TestScenarios(unittest.TestCase):
    def test_fifty_balanced(self):
        self.assertEqual(len(SCENARIOS), 50)
        counts = {}
        for s in SCENARIOS:
            counts[s["answer_key"]["root_cause"]] = counts.get(s["answer_key"]["root_cause"], 0) + 1
        self.assertEqual(sorted(counts.values()), [10] * 5)

    def test_answer_key_passes_gate(self):
        for s in SCENARIOS:
            with self.subTest(s["id"]):
                self.assertEqual(verify(key_adjustment(s), s, ALL_TOOLS), [])

    def test_gate_catches_zeroing_with_fresh_transfer(self):
        s = next(x for x in SCENARIOS if x["answer_key"]["action"] == "hold_atp")
        adj = dict(key_adjustment(s), action="zero_atp", new_atp=0)
        ids = {v["constraint"] for v in verify(adj, s, ALL_TOOLS)}
        self.assertIn("C1_no_zero_with_fresh_transfer", ids)

    def test_gate_catches_missing_signoff(self):
        s = next(x for x in SCENARIOS if x["answer_key"]["manager_signoff_required"])
        adj = dict(key_adjustment(s), manager_signoff_required=False)
        ids = {v["constraint"] for v in verify(adj, s, ALL_TOOLS)}
        self.assertIn("C2_manager_signoff_over_250", ids)

    def test_gate_catches_uncalled_evidence(self):
        s = SCENARIOS[0]
        ids = {v["constraint"] for v in verify(key_adjustment(s), s, ["get_store_inventory"])}
        self.assertIn("C4_grounded_evidence", ids)


if __name__ == "__main__":
    unittest.main()
