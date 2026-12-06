"""Prototypes, prepared and NOT activated (docs\\DESIGN-decomposition-learning.md).

Nothing in dispatch, the hook or the MCP server imports this module. Each prototype answers
{"enabled": false} unless its flag is set in config.json, and neither one runs a model, writes a file
or changes policy.
"""
from __future__ import annotations

import re

import amr_core

ITEM_RE = re.compile(r"^\s*(?:\d{1,2}[.)]|[-*•])\s+(.+)$", re.MULTILINE)


def decompose(text: str, cfg: dict, registry: dict) -> dict:
    """Split a request with an explicit list into stages and say which model each stage would get."""
    opts = cfg.get("decompose") or {}
    if opts.get("enabled") is not True:
        return {"enabled": False, "stages": []}
    request = amr_core.split_pasted(text)[0]
    items = [m.strip() for m in ITEM_RE.findall(request)][: int(opts.get("max_stages", 8))]
    if len(items) < 2:
        return {"enabled": True, "stages": [], "reason": "no explicit list of two or more stages"}
    stages = []
    for n, item in enumerate(items, 1):
        c = amr_core.classify(item)
        sel = amr_core.select_model(c, registry, cfg)
        stages.append({"n": n, "text": item, "score": c["score"], "category": c["category"],
                       "model": sel["selected"], "needs_authorization": c["human_authorization_required"]})
    return {"enabled": True, "stages": stages, "reason": "proposal only: nothing was dispatched"}


def learn_dry_run(con, cfg: dict, min_samples: int = 20) -> dict:
    """What learning would see in verified dispatch turns. A verified turn proves which model answered, not
    that the answer was good, so only the user's own feedback counts as a quality sample."""
    if (cfg.get("learning") or {}).get("use_verified_turns") is not True:
        return {"enabled": False, "proposals": []}
    rows = con.execute("""SELECT category, selected, COUNT(*) turns,
        SUM(CASE WHEN outcome IN ('fallback','failed') THEN 1 ELSE 0 END) not_executed,
        SUM(CASE WHEN feedback LIKE 'success:%' THEN 1 ELSE 0 END) good,
        SUM(CASE WHEN feedback LIKE 'failure:%' THEN 1 ELSE 0 END) bad
        FROM routing WHERE evidence_type='verified_turn' AND mode='code_dispatch'
        GROUP BY category, selected""").fetchall()
    groups = [dict(r) for r in rows]
    proposals = []
    for g in groups:
        judged = g["good"] + g["bad"]
        if judged >= min_samples and g["bad"] / judged > 0.3:
            proposals.append({"category": g["category"], "model": g["selected"], "judged": judged,
                              "failure_rate": round(g["bad"] / judged, 2),
                              "proposal": "raise minimum tier for this category by one",
                              "requires_user_approval": True})
    return {"enabled": True, "dry_run": True, "min_samples": min_samples, "groups": groups, "proposals": proposals,
            "basis": "verified dispatch turns; quality from explicit feedback only"}
