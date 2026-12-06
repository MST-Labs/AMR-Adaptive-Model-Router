"""AMR scorer for Claude's code-execution sandbox (claude.ai Chat, Cowork, mobile).

Uses the same amr_core.py (scoring + policy), scoring-rules.json, config.json and model-registry.json
as the local AMR install; install.py packages them together. It only scores and recommends: it
writes nothing, starts nothing, calls no model, and cannot change the conversation's model.

Usage:  python amr_score.py "the user's request" ["current model name"]
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import amr_core  # noqa: E402


def _load(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


amr_core.set_rules_loader(lambda: _load("scoring-rules.json"))
cfg, reg = _load("config.json"), _load("model-registry.json")
text = sys.argv[1] if len(sys.argv) > 1 else sys.stdin.read()
current = sys.argv[2] if len(sys.argv) > 2 else "current model"
c = amr_core.classify(text)
s = amr_core.select_model(c, reg, cfg)
_tiers = {"haiku": 1, "sonnet": 2, "opus": 3, "fable": 4}
ct = next((v for k, v in _tiers.items() if k in current.lower()), None)
rt = reg["models"][s["selected"]]["tier"] if s.get("selected") else None
step = "delegate_up" if (ct and rt and rt > ct) else "answer_yourself"
print(json.dumps({
    "difficulty": c["score"], "confidence": c["confidence"], "category": c["category"], "levels": c["levels"],
    "recommended_model": s.get("selected_label"), "action": s.get("action"), "reason": s.get("reason"),
    "risk_flags": c["risk_flags"], "verification_plan": s.get("verification_plan"),
    "policy_version": cfg["policy_version"], "next_step": step,
    "pasted_words_ignored": c["required_context"].get("pasted_words", 0),
    "indicator": f"AMR | {current} (unchanged) | Difficulty {c['score']}/100 | recommended {s.get('selected_label')}",
}, indent=2))
