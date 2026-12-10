"""One triage: the tool loop, the optional verification gate, and the record of what happened."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .tools import SUBMIT_SPEC, TOOL_SPECS, ScenarioTools
from .verifier import verify

ROOT = Path(__file__).resolve().parent.parent

RAW_SYSTEM = """You are an inventory triage assistant for a retailer.
A picker found an empty bay for a SKU that the app says is in stock.
Investigate with the read tools, then call submit_adjustment exactly once with your diagnosis and the adjustment you recommend."""

LAYER_SYSTEM = """You are the reasoning step of a retail inventory Intelligence Layer.
A picker found an empty bay for a SKU that the app says is in stock.
Use the ontology below as the meaning of every record and the constraints as hard rules.
Investigate with the read tools, then call submit_adjustment with your diagnosis and adjustment.
A deterministic verifier checks every submission against the constraints. If it rejects one,
you will receive the exact violations; fix them and submit again.

ONTOLOGY AND POLICY:
{ontology}"""


def build_system(config: str) -> str:
    if config == "raw":
        return RAW_SYSTEM
    ontology = (ROOT / "ontology.json").read_text()
    return LAYER_SYSTEM.format(ontology=ontology)


def run_triage(backend, scenario: dict, config: str, max_turns: int = 16, max_attempts: int = 3) -> dict:
    """config is "raw" (no ontology, no gate) or "layer" (ontology in the cached system prompt, gate on)."""
    tools = ScenarioTools(scenario)
    gate = config == "layer"
    trig = scenario["trigger"]
    user = f"Triage this anomaly.\nTRIGGER:{json.dumps({'store': trig['store'], 'sku': trig['sku'], 'at': trig['at'], 'message': trig['message']})}"
    backend.start(build_system(config), user, TOOL_SPECS + [SUBMIT_SPEC])

    attempts, turns, usage = [], [], {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0, "reasoning": 0}
    committed, error = None, None
    t0 = time.perf_counter()
    for _ in range(max_turns):
        t_call = time.perf_counter()
        try:
            out = backend.turn()
        except Exception as e:  # record API errors instead of hiding them
            error = f"{type(e).__name__}: {e}"
            break
        turns.append({"latency_s": round(time.perf_counter() - t_call, 3), "usage": out["usage"],
                      "raw_usage": out["raw_usage"], "tool_calls": [c["name"] for c in out["tool_calls"]]})
        for k in usage:
            usage[k] += out["usage"].get(k, 0)
        if not out["tool_calls"]:
            error = "model stopped without submitting"
            break
        results, done = [], False
        for c in out["tool_calls"]:
            if c["name"] != "submit_adjustment":
                results.append((c["id"], tools.call(c["name"], c["args"])))
                continue
            violations = verify(c["args"], scenario, tools.calls)
            attempts.append({"adjustment": c["args"], "violations": violations})
            if not gate:
                committed, done = c["args"], True
                results.append((c["id"], {"status": "committed"}))
            elif not violations:
                committed, done = c["args"], True
                results.append((c["id"], {"status": "committed"}))
            elif len(attempts) >= max_attempts:
                done = True
                results.append((c["id"], {"status": "rejected", "violations": violations, "final": True}))
            else:
                results.append((c["id"], {"status": "rejected", "violations": violations}))
        backend.tool_results(results)
        if done:
            break
    else:
        error = error or "turn limit reached"

    return {
        "scenario": scenario["id"],
        "config": config,
        "wall_clock_s": round(time.perf_counter() - t0, 3),
        "attempts": attempts,
        "committed": committed,
        "tools_called": tools.calls,
        "turns": turns,
        "usage": usage,
        "error": error,
    }
