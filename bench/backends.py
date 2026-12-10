"""Model backends. Each returns one assistant turn in a common shape:

    {"text": str, "tool_calls": [{"id", "name", "args"}], "usage": {...}, "raw_usage": {...}}

usage is normalized to input, cache_read, cache_write, output and reasoning
token counts. raw_usage keeps exactly what the API returned, so the cost math
can be re-checked later.

Backends:
  bedrock-chat      Bedrock's OpenAI-compatible Chat Completions endpoint. AWS documents
                    Ergo's reasoning_effort setting there.
  mock              No network. A fixed heuristic, for testing the plumbing only.
                    Its numbers must never be published.
"""
from __future__ import annotations

import json
import os


def _tool_defs_openai(specs):
    return [{"type": "function", "function": {"name": s["name"], "description": s["description"],
                                              "parameters": s["parameters"]}} for s in specs]


def normalize_chat_usage(u: dict) -> dict:
    """Bedrock's Chat Completions usage counts cache reads and cache writes inside prompt_tokens
    (checked on a real Ergo response, 2026-12-10). Split them out so each is priced at its own rate."""
    pd = u.get("prompt_tokens_details") or {}
    cd = u.get("completion_tokens_details") or {}
    cached = pd.get("cached_tokens") or 0
    written = pd.get("cache_write_tokens") or 0
    return {
        "input": (u.get("prompt_tokens") or 0) - cached - written,
        "cache_read": cached,
        "cache_write": written,
        "output": u.get("completion_tokens") or 0,  # includes reasoning tokens
        "reasoning": cd.get("reasoning_tokens") or 0,
    }


class BedrockChat:
    """Chat Completions on bedrock-runtime. Needs AWS_BEARER_TOKEN_BEDROCK (a Bedrock API key)."""

    def __init__(self, model: str, region: str, effort: str | None, max_tokens: int):
        from openai import OpenAI  # imported here so mock runs need no extra packages

        self.client = OpenAI(base_url=f"https://bedrock-runtime.{region}.amazonaws.com/openai/v1",
                             api_key=os.environ["AWS_BEARER_TOKEN_BEDROCK"])
        self.model, self.effort, self.max_tokens = model, effort, max_tokens

    def start(self, system: str, user: str, specs: list[dict]):
        self.tools = _tool_defs_openai(specs)
        self.messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def turn(self):
        kw = dict(model=self.model, messages=self.messages, tools=self.tools,
                  max_completion_tokens=self.max_tokens)
        if self.effort:
            kw["reasoning_effort"] = self.effort
        r = self.client.chat.completions.create(**kw)
        msg = r.choices[0].message
        self.messages.append(msg.model_dump(exclude_none=True))
        calls = [{"id": c.id, "name": c.function.name, "args": json.loads(c.function.arguments or "{}")}
                 for c in (msg.tool_calls or [])]
        u = r.usage.model_dump() if r.usage else {}
        usage = normalize_chat_usage(u)
        return {"text": msg.content or "", "tool_calls": calls, "usage": usage, "raw_usage": u}

    def tool_results(self, results: list[tuple[str, object]]):
        for call_id, content in results:
            self.messages.append({"role": "tool", "tool_call_id": call_id, "content": json.dumps(content)})


class Mock:
    """Reads every tool once, then guesses with simple rules. For testing the harness only."""

    ORDER = ["get_store_inventory", "get_bin_count", "get_asns", "get_pos_events", "get_shrink_log",
             "get_transfers", "get_ecom_holds", "get_sku", "get_store_notes"]

    def __init__(self, *a, **k):
        pass

    def start(self, system, user, specs):
        self.store, self.sku = json.loads(user.split("TRIGGER:", 1)[1])["store"], None
        self.trigger = json.loads(user.split("TRIGGER:", 1)[1])
        self.step, self.seen, self.n = 0, {}, 0

    def turn(self):
        self.n += 1
        usage = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0, "reasoning": 0}
        t = self.trigger
        if self.step < len(self.ORDER):
            name = self.ORDER[self.step]
            self.step += 1
            args = {"sku": t["sku"]} if name == "get_sku" else {"store": t["store"], "sku": t["sku"], "hours": 36}
            return {"text": "", "tool_calls": [{"id": f"m{self.n}", "name": name, "args": args}],
                    "usage": usage, "raw_usage": {}}
        inv, bins = self.seen["get_store_inventory"], self.seen["get_bin_count"]
        counted = bins[0]["counted_qty"] if bins else 0
        held = self.seen["get_ecom_holds"]["held_units"]
        open_t = [x for x in self.seen["get_transfers"] if x["status"] == "OPEN"]
        if open_t:
            rc, action, delta = "transfer_in_transit", "hold_atp", 0
        elif self.seen["get_asns"]:
            rc, action, delta = "mis_received_asn", "correct_receipt", counted - inv["on_hand"]
        else:
            rc, action, delta = "unrecorded_shrink", "post_shrink", counted - inv["on_hand"]
        release = held > counted and action != "hold_atp"
        new_atp = inv["atp"] if action == "hold_atp" else (0 if release else max(counted - held, 0))
        adj = {"root_cause": rc, "action": action, "store": t["store"], "sku": t["sku"], "on_hand_delta": delta,
               "new_atp": new_atp, "related_sku": None, "shrink_reason": "damage" if action == "post_shrink" else None,
               "release_holds": release, "manager_signoff_required": False,
               "evidence": ["get_store_inventory", "get_bin_count"]}
        return {"text": "", "tool_calls": [{"id": f"m{self.n}", "name": "submit_adjustment", "args": adj}],
                "usage": usage, "raw_usage": {}}

    def tool_results(self, results):
        for (cid, content), name in zip(results, [self.ORDER[self.step - 1]]):
            self.seen[name] = content


BACKENDS = {"bedrock-chat": BedrockChat, "mock": Mock}
