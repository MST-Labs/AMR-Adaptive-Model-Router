"""AMR core: pure scoring and policy logic (no I/O, no subprocesses, no network).

Shared by router.py (local engine, hook, launcher, MCP server) and by the uploaded claude.ai skill,
so every surface routes with exactly the same algorithm. Rules are supplied through set_rules_loader().
"""
from __future__ import annotations

import re

DIMENSIONS = ["reasoning", "technical", "risk", "research", "context", "creativity", "tools", "verification"]
CATEGORY_PRIORITY = ["security", "debugging", "trading", "analytics", "video", "web_development", "architecture",
                     "coding", "research", "creative", "translation", "formatting", "conversation"]
INTERNAL_MARKER = "<!-- amr-internal -->"


_RULES_LOADER = None


def set_rules_loader(fn) -> None:
    """Tell the core how to read scoring-rules.json (router.py and amr_score.py each provide one)."""
    global _RULES_LOADER
    _RULES_LOADER = fn
    _RULES_CACHE.clear()


# --------------------------------------------------------------------------- scoring

def score_from_levels(levels: dict, weights: dict) -> int:
    """score = sum(weight * level / 4), rounded half up once, using exact integer arithmetic.

    S = sum(weight * level) is an integer; S/4 rounded half up == (S + 2) // 4.
    (Python's round() uses banker's rounding, which would turn 2.5 into 2.)
    """
    s = 0
    for d in DIMENSIONS:
        lvl = levels.get(d, 0)
        if not isinstance(lvl, int) or isinstance(lvl, bool) or not 0 <= lvl <= 4:
            raise ValueError(f"level for {d} must be an integer 0-4, got {lvl!r}")
        w = weights[d]
        s += w * lvl
    score = (s + 2) // 4
    return max(0, min(100, score))


class Rules:
    def __init__(self, raw: dict):
        self.raw = raw
        self.version = raw.get("version", "?")
        self.weights = raw["weights"]
        if sorted(self.weights) != sorted(DIMENSIONS) or sum(self.weights.values()) != 100:
            raise ValueError("weights must cover the eight dimensions and sum to 100")
        f = re.IGNORECASE
        self.dim = {d: [(r["level"], [re.compile(p, f) for p in r["patterns"]]) for r in raw["dimensions"][d]] for d in DIMENSIONS}
        self.cat = {c: [re.compile(p, f) for p in ps] for c, ps in raw["categories"].items()}
        self.auth = {k: re.compile(p, f) for k, p in raw.get("human_authorization_flags", {}).items()}
        self.fast = [re.compile(p, f) for p in raw["fast_path"]["patterns"]]
        self.fast_max = raw["fast_path"]["max_words"]
        self.follow = [re.compile(p, f) for p in raw["followup"]["patterns"]]
        self.follow_max = raw["followup"]["max_words"]
        self.follow_decay = raw["followup"]["confidence_decay"]
        self.boosts = raw.get("structural_boosts", {})
        routine = raw.get("routine") or {}
        self.routine = [re.compile(p, f) for p in routine.get("patterns", [])]
        self.routine_exclude = re.compile(routine["exclude"], f) if routine.get("exclude") else None
        self.routine_max = routine.get("max_words", 40)
        self.opus = [re.compile(p, f) for p in raw.get("opus_signals", [])]
        self.security_work = [re.compile(p, f) for p in raw.get("security_work", [])]
        self.baselines = [(b["name"], re.compile(b["pattern"], f), b["min_levels"]) for b in raw.get("baselines", [])]


_RULES_CACHE: dict = {}


def get_rules(raw: dict | None = None) -> Rules:
    if raw is not None:
        parsed = Rules(raw)
        return parsed
    if "r" not in _RULES_CACHE:
        if _RULES_LOADER is None:
            raise RuntimeError("amr_core: no rules loader set")
        _RULES_CACHE["r"] = Rules(_RULES_LOADER())
    return _RULES_CACHE["r"]


def _ladder(value: int, ladder: list) -> int:
    lvl = 0
    for threshold, level in ladder:
        if value >= threshold:
            lvl = level
    return lvl


PATH_RE = re.compile(r"([A-Za-z]:\\[^\s\"']+|(?:\.{0,2}/)?[\w.-]+/[\w./-]+\.\w{1,5}|\b[\w-]+\.(?:py|js|ts|tsx|html|css|json|md|ps1|sql|mq5|csv)\b)")
ENUM_RE = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+", re.MULTILINE)
DELIVERABLE_WORDS = ["website", "logo", "report", "tests", "script", "video", "dashboard", "app", "api", "document",
                     "translation", "summary", "plan", "audit", "fix", "analysis", "chart", "caption", "readme"]
TOOL_WORDS = {"git": r"\bgit\b", "browser": r"\bbrowser\b", "python": r"\bpython\b", "ffmpeg": r"\bffmpeg\b",
              "web_search": r"\b(search the web|web search|look up|latest|current)\b", "sqlite": r"\bsqlite\b",
              "docker": r"\bdocker\b", "npm": r"\bnpm\b", "github": r"\bgithub\b"}


PASTED_BLOCK_RE = re.compile(r"<pasted_content\b[^>]*>(.*?)</pasted_content\b[^>]*>", re.IGNORECASE | re.DOTALL)
PASTED_PLACEHOLDER_RE = re.compile(r"\[Pasted text #\d+[^\]]*\]", re.IGNORECASE)


def split_pasted(text: str) -> tuple[str, int, bool]:
    """Separate the user's own words from pasted material.

    Returns (text_to_score, pasted_words, pasted_only). Pasted material counts only as context
    volume, so a short question about a long paste is scored by the question. When the message
    is nothing but pasted text, the paste itself is the request and is scored normally. One or
    two typed words ("fix this") are scored together with the paste they point at."""
    pasted = PASTED_BLOCK_RE.findall(text)
    own = PASTED_PLACEHOLDER_RE.sub(" ", PASTED_BLOCK_RE.sub(" ", text)).strip()
    if not pasted:
        return (own if own else text), 0, False
    pasted_text = "\n".join(p.strip() for p in pasted)
    if len(own.split()) < 3:
        return (own + "\n" + pasted_text).strip(), 0, not own
    return own, len(pasted_text.split()), False


# ---------------------------------------------------------- risk wording in context

# Risk words only count when they ask for something. These helpers ignore quoted material, descriptions
# and prohibitions. When in doubt they keep the flag: a false warning is cheaper than a missed one.
CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
QUOTE_LINE_RE = re.compile(r"^\s*>.*$", re.MULTILINE)
SPEAKER_RE = re.compile(r"^\s*(?:user|assistant|claude|chatgpt|you said|claude said)\s*:", re.IGNORECASE | re.MULTILINE)
FEATURE_RE = re.compile(r"\b(?:password|token|api key|credential)s?[ -](?:field|input|box|validation|reset (?:flow|page|form|link)|"
                        r"policy|manager|hashing|strength|screen|form|count|usage|budget|limit)s?\b", re.IGNORECASE)
SENTENCE_RE = re.compile(r"[.;!?\n]+(?=\s|$)")
NEGATOR_RE = re.compile(r"\b(?:never|do not|don['’]?t|must not|mustn['’]?t|should not|shouldn['’]?t|without|avoid|no|not|"
                        r"nooit|geen|niet|zonder)\b(?!\s+(?:forget|hesitate|mind|only|matter|worry|just)\b)", re.IGNORECASE)
BREAKER_RE = re.compile(r"\b(?:but|however|then|instead|just|please|so|afterwards|after that|maar|daarna|dus)\b", re.IGNORECASE)
DESCRIPTIVE_RE = re.compile(r"^\W*(?:what (?:is|are|does|do)\b|why\b|explain\b|describe\b|define\b|summari[sz]e\b|"
                            r"translate\b|vertaal\b|wat (?:is|betekent)\b|waarom\b|leg uit\b)", re.IGNORECASE)
FOLLOW_ON_RE = re.compile(r"(?:\b(?:and|then|en)\b|,)\s+(?:then\s+)?(?:delete|drop|publish|post|send|place|force|store|enter|"
                          r"change|share|verwijder|publiceer)\b", re.IGNORECASE)


def risk_view(text: str) -> str:
    """The part of a request in which risk wording can be an instruction."""
    t = QUOTE_LINE_RE.sub(" ", CODE_FENCE_RE.sub(" ", text))
    speakers = list(SPEAKER_RE.finditer(t))
    if len(speakers) >= 2:  # a pasted chat transcript
        end = t.find("\n\n", speakers[-1].end())
        t = t[:speakers[0].start()] + (t[end:] if end >= 0 else "")
    return FEATURE_RE.sub(" ", t)


def _negated(sentence: str, start: int) -> bool:
    negators = list(NEGATOR_RE.finditer(sentence, 0, start))
    if not negators:
        return False
    neg = negators[-1]
    between = sentence[neg.end():start]
    if BREAKER_RE.search(between) or len(between.split()) > 10:
        return False
    if "," in between:  # a comma ends the prohibition unless it is clearly a list ("a, b or c")
        word = neg.group(0).lower()
        joiner = r"\bof\b" if word in ("nooit", "geen", "niet") else r"\b(?:or|nor)\b"  # "of" is Dutch for "or"
        if word in ("without", "zonder") or not re.search(joiner, sentence[neg.end():]):
            return False
    return True


def active_match(pattern: re.Pattern, view: str) -> bool:
    """True if the pattern occurs at least once as something that is asked for."""
    for sentence in SENTENCE_RE.split(view):
        if DESCRIPTIVE_RE.search(sentence) and not FOLLOW_ON_RE.search(sentence):
            continue
        if any(not _negated(sentence, m.start()) for m in pattern.finditer(sentence)):
            return True
    return False


# A short message that opens like a follow-up ("and what is 9 + 3?") but refers to nothing earlier
# is scored on its own words. When in doubt it stays tied to the previous task.
OPENER_RE = re.compile(r"^\W*(?:(?:and|also|now|so|then|next|en|nu)\b[\s,:]*)+", re.IGNORECASE)
BACKREF_RE = re.compile(r"\b(?:it|its|that|this|these|those|them|they|their|same|again|one|ones|above|below|previous|"
                        r"earlier|before|else|instead|too|also|more|another|rest|other|others|he|she|his|her|there|"
                        r"het|dat|dit|deze|die|ze|ook|weer|nog)\b|\b(?:what|how) about\b", re.IGNORECASE)
ARITHMETIC_RE = re.compile(r"^\W*(?:what(?:'s| is)|how much is|calculate|compute|bereken|hoeveel is|wat is)?"
                           r"(?=[^a-z]*\d\s*[+\-*/x×÷^%]\s*\(?\d)[\s\d().,+\-*/x×÷%^=?]+$", re.IGNORECASE)
LOOSE_THE_RE = re.compile(r"\bthe\b(?!(?:\s+[\w'’-]+){1,2}\s+of\b)", re.IGNORECASE)


def standalone_words(text: str, rules: "Rules") -> str | None:
    """The request inside a follow-up-looking message, if it is simple and refers to nothing earlier."""
    rest = OPENER_RE.sub("", text, count=1).strip()
    if not rest or rest == text.strip():
        return None
    if ARITHMETIC_RE.match(rest):
        return rest
    if (len(rest.split()) < 4 or BACKREF_RE.search(rest) or LOOSE_THE_RE.search(rest)
            or not any(p.search(rest) for p in rules.routine)
            or (rules.routine_exclude and rules.routine_exclude.search(rest))):
        return None
    return rest


# A courtesy opening ("Thanks.", "OK, now") says nothing about the task; routine patterns are anchored at the start.
COURTESY_RE = re.compile(r"^\W*(?:(?:thanks?(?: you)?(?: (?:so|very) much)?|thx|great|ok(?:ay)?|perfect|nice|cool|good|"
                         r"alright|got it|understood|super|bedankt|dank je)\b[^.!?\n]{0,25}[.!?,:;]+\s*)+", re.IGNORECASE)
LEAD_WORD_RE = re.compile(r"^\W*(?:(?:and|also|now|next|then|so|nu|dan|en)\b[,\s]*)+", re.IGNORECASE)
# The text a translate/rewrite request hands over is material, not part of the task.
QUOTED_RE = re.compile(r"""(?<!\w)'[^'\n]{1,300}'(?!\w)|"[^"\n]{1,300}"|“[^”\n]{1,300}”|‘[^’\n]{1,300}’""")


def classify(text, context: dict | None = None, rules: Rules | None = None) -> dict:
    """Return a structured classification. Never raises on bad input; returns category 'invalid'."""
    rules = rules or get_rules()
    context = context or {}
    base = {"schema": "amr.classification/1", "rules_version": rules.version}
    if not isinstance(text, str) or not text.strip():
        return {**base, "valid": False, "error": "empty or non-text input", "category": "invalid",
                "objective": "", "deliverables": [], "levels": {d: 0 for d in DIMENSIONS},
                "evidence": {}, "score": 0, "confidence": 0.0, "required_tools": [], "required_context": {},
                "risk_flags": [], "human_authorization_required": False, "fast_path": False, "followup": False}
    t, pasted_words, pasted_only = split_pasted(text.replace(INTERNAL_MARKER, "").strip())
    words = len(t.split())
    levels = {d: 0 for d in DIMENSIONS}
    evidence: dict = {d: [] for d in DIMENSIONS}
    signals = 0

    fast = words <= rules.fast_max and any(p.search(t) for p in rules.fast)
    if t.startswith("/"):
        fast = True
        evidence["reasoning"].append("slash command: Claude Code handles it")

    prev = context.get("previous")
    followup = (not fast and prev is not None and words <= rules.follow_max and any(p.search(t) for p in rules.follow))
    if followup:
        own = standalone_words(t, rules)
        if own:
            t, words, followup = own, len(own.split()), False

    lead = LEAD_WORD_RE.sub("", COURTESY_RE.sub("", t)) or t
    transform = bool(rules.routine) and any(p.search(lead) for p in rules.routine)
    scored = QUOTED_RE.sub(" ", lead) if transform else t

    if followup:
        levels = {d: int(prev["levels"].get(d, 0)) for d in DIMENSIONS}
        for d in DIMENSIONS:
            evidence[d] = ["inherited from previous turn in this session"]
        category = "followup:" + str(prev.get("category", "general")).split(":")[-1]
        confidence = round(min(0.95, float(prev.get("confidence", 0.7)) * rules.follow_decay), 2)
    elif fast:
        category = "conversation"
        confidence = 0.95
    else:
        asked = risk_view(t)
        for d in DIMENSIONS:
            for level, pats in rules.dim[d]:
                for p in pats:
                    m = active_match(p, asked) if d == "risk" else p.search(scored)
                    if m:
                        signals += 1
                        if level > levels[d]:
                            levels[d] = level
                        evidence[d].append(f"L{level}:{p.pattern[:40]}")
                        break
        b = rules.boosts
        paths = len(PATH_RE.findall(t))
        enum_items = len(ENUM_RE.findall(t))
        ctx_lvl = max(_ladder(words, b.get("context_words", [])), _ladder(paths, b.get("context_paths", [])))
        if context.get("attachments"):
            ctx_lvl = max(ctx_lvl, 2)
        if pasted_words:
            p_lvl = _ladder(pasted_words, b.get("context_words", []))
            if p_lvl > levels["context"] and p_lvl > ctx_lvl:
                evidence["context"].append(f"pasted material: {pasted_words} words, scored as context only")
            ctx_lvl = max(ctx_lvl, p_lvl)
        if ctx_lvl > levels["context"]:
            levels["context"] = ctx_lvl
            evidence["context"].append(f"structure: {words} words, {paths} paths")
            signals += 1
        enum_lvl = _ladder(enum_items, b.get("enumerated_items", []))
        if enum_lvl:
            for d in ("reasoning", "context"):
                if enum_lvl > levels[d]:
                    levels[d] = enum_lvl
                    evidence[d].append(f"structure: {enum_items} enumerated requirements")
            signals += 1
        if "```" in t and levels["technical"] < b.get("code_block_raises_technical_to", 2):
            levels["technical"] = b.get("code_block_raises_technical_to", 2)
            evidence["technical"].append("structure: code block present")
            signals += 1
        baseline_hit = False
        for name, pat, mins in rules.baselines:
            if pat.search(t):
                baseline_hit = True
                for d, lv in mins.items():
                    if d == "risk" and not active_match(pat, risk_view(t)):
                        continue
                    if lv > levels[d]:
                        levels[d] = lv
                        evidence[d].append(f"baseline:{name}")
        counts = {c: sum(1 for p in pats if (active_match(p, asked) if c == "security" else p.search(t)))
                  for c, pats in rules.cat.items()}
        if rules.security_work:
            # the security category carries an Opus floor, so mentioning the topic is not enough: it needs
            # work asked on a system (review, audit, test or harden it, find or fix its weaknesses)
            sec = any(active_match(p, asked) for p in rules.security_work)
            counts["security"] = max(1, counts.get("security", 0)) if sec else 0
        best = max(counts.values()) if counts else 0
        if best == 0:
            category = "general"
        else:
            tied = [c for c in CATEGORY_PRIORITY if counts.get(c, 0) == best]
            category = tied[0] if tied else max(counts, key=counts.get)
        n_top = sum(1 for v in counts.values() if v == best) if best else 0
        confidence = 0.5 + 0.06 * min(signals, 6) + (0.1 if n_top == 1 else 0) + (0.05 if baseline_hit else 0)
        if words < 4 and signals == 0:
            confidence = 0.35
        if n_top > 2:
            confidence -= 0.1
        confidence = round(max(0.05, min(0.95, confidence)), 2)

    score = score_from_levels(levels, rules.weights)
    # Haiku needs positive evidence; Opus has its own. Both are judged on the words, not on the score.
    if followup:
        routine, deep = bool(prev.get("routine", True)), bool(prev.get("deep", False))
    else:
        asked = risk_view(t)
        deep = any(active_match(p, asked) for p in rules.opus + rules.security_work)
        routine = fast or not rules.routine or (words <= rules.routine_max and not deep
                                                and any(p.search(lead) for p in rules.routine)
                                                and not (rules.routine_exclude and rules.routine_exclude.search(t)))
    risk_flags = [k for k, p in rules.auth.items() if active_match(p, risk_view(t))] if not followup else list(prev.get("risk_flags", []))
    # a very short, low-scoring request with no warning flag needs no further proof that Haiku is enough
    short = (getattr(rules, "raw", {}) or {}).get("short_routine") or {}
    if (not routine and not followup and not deep and not risk_flags and short
            and words <= short.get("max_words", 0) and score <= short.get("max_score", -1)):
        routine = True
    tools = [k for k, p in TOOL_WORDS.items() if re.search(p, t, re.IGNORECASE)]
    deliverables = [w for w in DELIVERABLE_WORDS if re.search(rf"\b{w}s?\b", t, re.IGNORECASE)]
    objective = " ".join(t.split()[:14]) + ("…" if words > 14 else "")
    return {**base, "valid": True, "category": category, "objective": objective, "deliverables": deliverables,
            "levels": levels, "evidence": {d: v[:3] for d, v in evidence.items() if v}, "score": score,
            "confidence": confidence, "required_tools": tools,
            "required_context": {"words": words, "paths": len(PATH_RE.findall(t)) if not fast else 0,
                                 "pasted_words": pasted_words, "pasted_only": pasted_only},
            "risk_flags": risk_flags, "human_authorization_required": bool(risk_flags) and levels["risk"] >= 3,
            "fast_path": fast, "followup": followup, "routine": routine, "deep": deep}


def validate_classification(c: dict) -> list[str]:
    errs = []
    for k in ("category", "levels", "score", "confidence", "risk_flags"):
        if k not in c:
            errs.append(f"missing {k}")
    if errs:
        return errs
    for d in DIMENSIONS:
        v = c["levels"].get(d)
        if not isinstance(v, int) or not 0 <= v <= 4:
            errs.append(f"level {d} out of range: {v!r}")
    if not isinstance(c["score"], int) or not 0 <= c["score"] <= 100:
        errs.append("score out of range")
    if not isinstance(c["confidence"], (int, float)) or not 0 <= c["confidence"] <= 1:
        errs.append("confidence out of range")
    return errs


# --------------------------------------------------------------------------- policy

def tier_for_score(score: int, config: dict) -> str:
    for name, (lo, hi) in config["thresholds"].items():
        if lo <= score <= hi:
            return name
    raise ValueError(f"score {score} not covered by thresholds")


def eligible(model: dict, req: dict | None = None) -> tuple[bool, str]:
    if not model.get("enabled"):
        return False, "disabled"
    if model.get("available") is not True:
        return False, "not available"
    if model.get("billing_route") != "subscription":
        return False, f"billing route '{model.get('billing_route')}' is not the subscription"
    req = req or {}
    limit = model.get("context_limit_tokens")
    need = req.get("context_tokens")
    if limit and need and need > limit:
        return False, f"context {need} tokens exceeds limit {limit}"
    for cap in req.get("capabilities", []):
        if cap not in model.get("capabilities", []):
            return False, f"missing capability '{cap}'"
    return True, "eligible"


def select_model(c: dict, registry: dict, config: dict, previous_selected: str | None = None,
                 requirements: dict | None = None) -> dict:
    """Choose the least resource-intensive eligible model whose tier meets the requirement."""
    rules_raw = get_rules().raw
    models = registry["models"]
    order = sorted(models, key=lambda m: models[m]["tier"])
    rank = {m: models[m]["tier"] for m in order}
    reasons = []
    if not c.get("valid", True):
        return {"selected": None, "action": "clarify", "reason": "input was empty or malformed; ask the user",
                "candidates": [], "required_tier": None, "degraded": False, "reassessed": False}

    base_tier = tier_for_score(c["score"], config)
    required = base_tier
    reasons.append(f"score {c['score']} -> {base_tier} band")
    forced = False
    risk_floor = rules_raw.get("risk_min_tier", {}).get(str(c["levels"]["risk"]))
    if risk_floor and rank[risk_floor] > rank[required]:
        required, forced = risk_floor, True
        reasons.append(f"risk level {c['levels']['risk']} -> minimum {risk_floor}")
    cat_floor = rules_raw.get("category_min_tier", {}).get(c["category"].split(":")[-1])
    if cat_floor and rank[cat_floor] > rank[required]:
        required, forced = cat_floor, True
        reasons.append(f"category {c['category']} -> minimum {cat_floor}")

    reassessed = False
    if c["confidence"] < config["confidence_threshold"] and not c.get("fast_path"):
        lo, hi = config["thresholds"][base_tier]
        if hi - c["score"] <= 10:
            # one tier above the score band; it never stacks on top of a risk or category floor
            higher = [m for m in order if rank[m] == rank[base_tier] + 1]
            if higher and rank[higher[0]] > rank[required]:
                required = higher[0]
                reassessed = True
                reasons.append(f"low confidence {c['confidence']} near band edge -> one tier up")
        else:
            reasons.append(f"low confidence {c['confidence']} but far from band edge; kept")

    # evidence floors, applied after the low-confidence step so that they never stack with it
    floor, why = None, ""
    if c.get("deep"):
        floor, why = "opus", "deep-analysis wording"
    elif config.get("evidence_floor", False) and not c.get("routine", True) and not c.get("fast_path"):
        floor, why = "sonnet", "no sign that this is routine"
    elif config.get("flag_floor", False) and c.get("risk_flags") and not c.get("fast_path"):
        # middle option: only a request that raised a warning flag may not go below Sonnet
        floor, why = "sonnet", "warning flag raised (" + ",".join(map(str, c["risk_flags"]))[:60] + ")"
    if floor and rank[floor] > rank[required]:
        required, forced = floor, True
        reasons.append(f"{why} -> minimum {floor}")

    # hysteresis: avoid flapping on discretionary changes
    if previous_selected in models and not forced and not reassessed and previous_selected != required:
        h = config["hysteresis_points"]
        if rank[required] > rank[previous_selected]:
            margin = c["score"] - config["thresholds"][required][0]
        else:
            margin = config["thresholds"][previous_selected][0] - c["score"]
        if margin < h and eligible(models[previous_selected], requirements)[0]:
            reasons.append(f"hysteresis: kept {previous_selected} (margin {margin} < {h})")
            required = previous_selected

    candidates, excluded = [], {}
    for m in order:
        ok, why = eligible(models[m], requirements)
        if ok:
            candidates.append(m)
        else:
            excluded[m] = why
    meets = [m for m in candidates if rank[m] >= rank[required]]
    degraded = False
    if meets:
        selected = meets[0]
        if selected != required:
            reasons.append(f"{required} not eligible ({excluded.get(required, '?')}); next eligible is {selected}")
    elif candidates:
        selected = candidates[-1]
        degraded = True
        reasons.append(f"no eligible model at or above {required} ({excluded.get(required, '?')}); "
                       f"best verified alternative {selected}; disclose possible quality limit")
    else:
        return {"selected": None, "action": "report_limitation", "reason": "no eligible model", "candidates": [],
                "excluded": excluded, "required_tier": required, "degraded": True, "reassessed": reassessed}

    if not c.get("valid", True):
        action = "clarify"
    elif c.get("human_authorization_required"):
        action = "require_human_authorization"
    elif c["confidence"] < 0.4 and c["required_context"].get("words", 0) < 4 and not c.get("followup"):
        action = "clarify_if_material"
    elif c.get("fast_path"):
        action = "answer_directly"
    elif len(c.get("deliverables", [])) >= 3 and rank[selected] >= 2:
        action = "decompose"
    else:
        action = "route"
    m = models[selected]
    return {"selected": selected, "selected_id": m["resolved_id"], "selected_label": m["label"],
            "worker_agent": m["worker_agent"], "required_tier": required, "candidates": candidates,
            "excluded": excluded, "degraded": degraded, "reassessed": reassessed, "action": action,
            "reason": "; ".join(reasons), "verification_plan": verification_plan(c)}


def verification_plan(c: dict) -> list[str]:
    cat = c["category"].split(":")[-1]
    plan = {"coding": ["run existing tests", "lint"], "debugging": ["reproduce", "run tests after fix"],
            "web_development": ["render and inspect page", "accessibility check"],
            "research": ["verify claims against primary sources"], "analytics": ["recompute figures in code"],
            "trading": ["paper-trading only", "independent validation"], "security": ["independent review"],
            "translation": ["spot-check meaning"], "formatting": ["compare output to input"],
            "video": ["ffprobe and frame check"]}.get(cat, ["basic check against the request"])
    if c["levels"]["risk"] >= 3 and "independent review" not in plan:
        plan.append("independent review (quality-controller)")
    if c.get("human_authorization_required"):
        plan.append("explicit human authorization before any external or irreversible action")
    return plan


# --------------------------------------------------------------------------- escalation

def next_action(unit: dict, registry: dict, config: dict) -> dict:
    """Pure decision function for one work unit after an attempt.

    unit: model, attempts_on_model, escalations, result, side_effects_possible,
          side_effects_checked, remaining_routine
    result: success | failed_tests | incomplete | error | uncertain | capability_mismatch |
            billing_error | auth_error | unsafe | refusal | rate_limited |
            budget_cap | timeout | cancelled | model_unavailable
    """
    models = registry["models"]
    order = sorted((m for m in models if eligible(models[m])[0]), key=lambda m: models[m]["tier"])
    r = unit["result"]
    cur = unit["model"]
    if r == "cancelled":
        return {"action": "stop", "reason": "cancelled by the user"}
    if r in ("billing_error", "auth_error", "rate_limited", "budget_cap", "timeout"):
        return {"action": "stop", "reason": f"{r}: never retry or switch models to get around billing, auth or rate limits"}
    if r in ("unsafe", "refusal"):
        return {"action": "stop", "reason": "never escalate to evade a safety refusal or permission boundary"}
    if r == "success":
        if unit.get("remaining_routine") and cur in order and order.index(cur) > 0:
            return {"action": "deescalate", "model": order[0], "reason": "remaining work is routine"}
        return {"action": "done"}
    if unit.get("side_effects_possible") and not unit.get("side_effects_checked"):
        return {"action": "check_side_effects", "reason": "verify whether the failed attempt already changed anything before retrying"}
    higher = [m for m in order if cur in models and models[m]["tier"] > models[cur]["tier"]]
    if r not in ("capability_mismatch", "model_unavailable") and unit.get("attempts_on_model", 1) <= config["max_same_model_retries"]:
        return {"action": "retry", "model": cur, "reason": f"{r}: one same-model retry"}
    if unit.get("escalations", 0) < config["max_escalations"] and higher:
        return {"action": "escalate", "model": higher[0], "reason": f"{r}: escalate one tier"}
    return {"action": "report_limitation", "reason": "retry and escalation limits reached or no higher eligible model"}
