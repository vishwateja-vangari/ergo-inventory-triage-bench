"""Run the benchmark on Amazon Bedrock and write one JSONL row per triage.

Every call costs money. Start with --limit 2 and read the output before a full run.

    # Ergo, raw prompt (Baseline A)
    python3 run_bedrock_eval.py --run ergo-raw --model us.amazon.ergo-1.0 --backend bedrock-chat \
        --config raw --effort medium

    # Ergo with the Intelligence Layer and the gate (System B)
    python3 run_bedrock_eval.py --run ergo-layer --model us.amazon.ergo-1.0 --backend bedrock-chat \
        --config layer --effort medium

    # Reasoning effort sweep for System B
    for e in low medium high xhigh max; do
      python3 run_bedrock_eval.py --run ergo-layer-$e --model us.amazon.ergo-1.0 --backend bedrock-chat \
          --config layer --effort $e
    done

    # Every real run adds its estimated cost to results/spend.json (git-ignored, your own ledger)
    # and stops before a triage that could push the total past --budget (default $9.50).
    # results/study-spend.json is the ledger from the published study.

    # Plumbing test, no network, never publish
    python3 run_bedrock_eval.py --run mock --backend mock --config layer
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path

from bench.agent import run_triage
from bench.backends import BACKENDS

ROOT = Path(__file__).resolve().parent
LEDGER = ROOT / "results" / "spend.json"
FIRST_TRIAGE_RESERVE = 0.60  # worst case before any data: 16 turns near the 8,192 output cap


def triage_cost(usage: dict, price: dict) -> float:
    return (usage["input"] * price["input"] + usage["cache_read"] * price["cache_read"]
            + usage["cache_write"] * price["cache_write"] + usage["output"] * price["output"]) / 1e6


def pick(files: list[Path], per_class: int | None, limit: int | None) -> list[Path]:
    if per_class:
        seen, chosen = {}, []
        for f in files:
            rc = json.loads(f.read_text())["answer_key"]["root_cause"]
            if seen.get(rc, 0) < per_class:
                seen[rc] = seen.get(rc, 0) + 1
                chosen.append(f)
        files = chosen
    return files[:limit]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--run", required=True, help="name for this run; results/<run>.jsonl")
    p.add_argument("--backend", choices=sorted(BACKENDS), required=True)
    p.add_argument("--model", default="us.amazon.ergo-1.0")
    p.add_argument("--region", default="us-east-1",
                   help="Bedrock Runtime endpoint Region. The us. profile serves from us-east-2 whichever US Region you call")
    p.add_argument("--config", choices=["raw", "layer"], required=True)
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--max-tokens", type=int, default=8192,
                   help="AWS advises at least 8192 for Ergo because reasoning uses part of it")
    p.add_argument("--limit", type=int, help="only the first N scenarios")
    p.add_argument("--per-class", type=int, help="only the first N scenarios of each root cause")
    p.add_argument("--scenarios", default="scenarios")
    p.add_argument("--budget", type=float, default=9.50, help="stop before total estimated spend passes this (USD)")
    a = p.parse_args()

    files = pick(sorted((ROOT / a.scenarios).glob("s*.json")), a.per_class, a.limit)
    if not files:
        sys.exit("no scenarios; run generate_scenarios.py first")
    out = ROOT / "results" / f"{a.run}.jsonl"
    out.parent.mkdir(exist_ok=True)

    meta = {"_meta": True, "run": a.run, "backend": a.backend, "model": a.model if a.backend != "mock" else "mock",
            "region": a.region, "config": a.config, "effort": a.effort, "max_tokens": a.max_tokens,
            "started_at": datetime.now(timezone.utc).isoformat(), "python": platform.python_version(),
            "pricing": json.loads((ROOT / "pricing.json").read_text()).get(a.model)}
    real = a.backend != "mock"
    price = meta["pricing"]
    if real and not price:
        sys.exit(f"no price for {a.model} in pricing.json; refusing to run without a cost estimate")
    ledger = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"total_usd": 0.0, "triages": 0, "max_triage_usd": 0.0}
    with out.open("w") as f:
        f.write(json.dumps(meta) + "\n")
        for path in files:
            if real:
                reserve = max(ledger["max_triage_usd"] * 2, 0.05) if ledger["triages"] else FIRST_TRIAGE_RESERVE
                if ledger["total_usd"] + reserve > a.budget:
                    print(f"BUDGET STOP: spent ~${ledger['total_usd']:.2f}, next triage could add ~${reserve:.2f}, budget ${a.budget:.2f}")
                    break
            scenario = json.loads(path.read_text())
            kw = dict(model=a.model, region=a.region, effort=a.effort, max_tokens=a.max_tokens)
            backend = BACKENDS[a.backend](**kw)
            row = run_triage(backend, scenario, a.config)
            f.write(json.dumps(row) + "\n")
            f.flush()
            if real:
                c = triage_cost(row["usage"], price)
                ledger["total_usd"] = round(ledger["total_usd"] + c, 6)
                ledger["triages"] += 1
                ledger["max_triage_usd"] = max(ledger["max_triage_usd"], c)
                LEDGER.write_text(json.dumps(ledger, indent=2) + "\n")
            status = row["error"] or ("committed" if row["committed"] else "no commit")
            spent = f"  spent ~${ledger['total_usd']:.2f}" if real else ""
            print(f"{scenario['id']}  {row['wall_clock_s']:>7.2f}s  attempts={len(row['attempts'])}  {status}{spent}")
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
