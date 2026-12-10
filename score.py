"""Score result files against the answer keys and print the two tables for the post.

    python3 score.py results/ergo-raw.jsonl results/ergo-layer.jsonl
    python3 score.py --sweep results/ergo-layer-low.jsonl ... results/ergo-layer-max.jsonl

Definitions (the post uses the same words):
  Root-cause accuracy (pass@1)  first submission names the right root cause.
  Correct action (pass@1)       first submission matches the answer key on every scored field.
  Verified pass@3               the committed adjustment matches the answer key, within three
                                gated attempts. The raw config has no gate, so it gets one attempt.
  Silent policy violations      committed adjustments that break a constraint. With the gate on,
                                this is zero by construction, so also see the next lines.
  Business-rule breaks          committed adjustments that break a constraint other than C4, the
                                evidence-format rule. The raw config is never told that evidence
                                means tool names, so this is the fair comparison. The post uses it.
  Committed but wrong           committed adjustments that pass every constraint and still
                                disagree with the answer key. The gate cannot catch these.
  Wrong fix committed           committed adjustments that disagree with the answer key, whether
                                or not they broke a rule. The post uses it.
  Cost per 1,000 triages        token counts from the API times pricing.json, times 1,000 / n.
"""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

from bench.backends import normalize_chat_usage

ROOT = Path(__file__).resolve().parent
SCORED = ("root_cause", "action", "on_hand_delta", "new_atp", "release_holds", "manager_signoff_required")


def load(path: Path):
    rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    meta = next((r for r in rows if r.get("_meta")), {})
    return meta, [r for r in rows if not r.get("_meta")]


def key_for(sid: str) -> dict:
    return json.loads((ROOT / "scenarios" / f"{sid}.json").read_text())["answer_key"]


def matches(adj: dict | None, key: dict) -> bool:
    if not adj:
        return False
    if any(adj.get(f) != key[f] for f in SCORED):
        return False
    if key["action"] == "reclass_sales" and adj.get("related_sku") != key["related_sku"]:
        return False
    return True


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}%" if d else "n/a"


def summarize(path: Path) -> dict:
    meta, rows = load(path)
    n = len(rows)
    rc1 = act1 = verified = silent = wrong = biz = wrong_any = errors = 0
    for r in rows:
        key = key_for(r["scenario"])
        first = r["attempts"][0]["adjustment"] if r["attempts"] else None
        rc1 += bool(first and first.get("root_cause") == key["root_cause"])
        act1 += matches(first, key)
        verified += matches(r["committed"], key)
        errors += bool(r["error"])
        if r["committed"]:
            last = r["attempts"][-1]
            if last["violations"]:
                silent += 1
            elif not matches(r["committed"], key):
                wrong += 1
            biz += any(v["constraint"] != "C4_grounded_evidence" for v in last["violations"])
            wrong_any += not matches(r["committed"], key)
    lat = sorted(r["wall_clock_s"] for r in rows)
    # Recompute from what the API returned, so a later fix to the accounting applies to old runs too.
    for r in rows:
        if r["turns"] and "prompt_tokens" in (r["turns"][0].get("raw_usage") or {}):
            us = [normalize_chat_usage(t["raw_usage"]) for t in r["turns"]]
            r["usage"] = {k: sum(u[k] for u in us) for k in us[0]}
    tok = {k: sum(r["usage"][k] for r in rows) for k in ("input", "cache_read", "cache_write", "output", "reasoning")}
    price = meta.get("pricing")
    cost = None
    if price and n:
        cost = (tok["input"] * price["input"] + tok["cache_read"] * price["cache_read"]
                + tok["cache_write"] * price["cache_write"] + tok["output"] * price["output"]) / 1e6 * 1000 / n
    return {
        "run": meta.get("run", path.stem), "model": meta.get("model"), "effort": meta.get("effort"),
        "mock": meta.get("backend") == "mock", "n": n,
        "root_cause_pass1": pct(rc1, n), "action_pass1": pct(act1, n), "verified_pass3": pct(verified, n),
        "silent_violations": pct(silent, n), "committed_but_wrong": pct(wrong, n),
        "business_rule_breaks": pct(biz, n), "wrong_committed": pct(wrong_any, n), "errors": errors,
        "p50_s": round(statistics.median(lat), 2) if lat else None,
        "p95_s": round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 2) if lat else None,
        "avg_output_tokens": round(tok["output"] / n) if n else None,
        "avg_reasoning_tokens": round(tok["reasoning"] / n) if n else None,
        "cache_read_share": pct(tok["cache_read"], tok["cache_read"] + tok["input"] + tok["cache_write"]),
        "cost_per_1000": f"${cost:,.2f}" if cost is not None else "no price",
    }


def table(rows: list[dict], cols: list[tuple[str, str]]) -> str:
    head = "| " + " | ".join(c for _, c in cols) + " |\n| " + " | ".join("---" for _ in cols) + " |\n"
    return head + "\n".join("| " + " | ".join(str(r[k]) for k, _ in cols) + " |" for r in rows)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--sweep", action="store_true")
    a = p.parse_args()
    rows = [summarize(f) for f in a.files]
    if any(r["mock"] for r in rows):
        print("MOCK RESULTS. These test the harness and must never be published.\n")
    if a.sweep:
        cols = [("effort", "Reasoning effort"), ("root_cause_pass1", "Root cause pass@1"),
                ("verified_pass3", "Verified pass@3"), ("avg_output_tokens", "Avg output tokens"),
                ("avg_reasoning_tokens", "Avg reasoning tokens"), ("p50_s", "P50 s"), ("p95_s", "P95 s"),
                ("cost_per_1000", "Cost / 1,000")]
    else:
        cols = [("run", "Configuration"), ("root_cause_pass1", "Root cause pass@1"),
                ("action_pass1", "Correct action pass@1"), ("verified_pass3", "Verified pass@3"),
                ("business_rule_breaks", "Business-rule breaks"), ("wrong_committed", "Wrong fix committed"),
                ("silent_violations", "Silent violations"), ("committed_but_wrong", "Committed but wrong"),
                ("p50_s", "P50 s"), ("p95_s", "P95 s"), ("cost_per_1000", "Cost / 1,000"), ("errors", "Errors")]
    print(table(rows, cols))
    print("\nTotal triages:", sum(r["n"] for r in rows))


if __name__ == "__main__":
    main()
