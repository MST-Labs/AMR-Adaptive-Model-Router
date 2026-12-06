# AMR routing policy v1.0.0

## 1. Difficulty score
Each of eight dimensions gets an ordinal level from 0 to 4 (none, low, moderate, high, exceptional).
Score = round-half-up( Σ weight × level / 4 ), giving 0–100. The code computes this exactly as `(Σ weight×level + 2) // 4`.

| Dimension | Weight | Anchors 0 → 4 |
|---|---|---|
| Reasoning complexity | 25 | direct recall → single inference → several dependent steps → competing hypotheses → novel complex reasoning |
| Technical difficulty | 20 | no implementation → routine operation → standard component → multi-system debugging → novel architecture |
| Accuracy / consequences of error | 15 | negligible → reversible → meaningful rework → sensitive / high consequence → severe or irreversible |
| Research | 10 | none → known source → multiple sources → conflicting evidence → extensive synthesis |
| Context volume | 10 | one short item → small context → several artifacts → large codebase → cross-project dependencies |
| Creativity | 10 | none → routine wording → original alternatives → distinctive strategy → novel constrained design |
| Tool / integration complexity | 5 | none → one routine tool → several tools → dependent integrations → complex orchestration |
| Verification | 5 | trivial → basic check → tests / source checks → independent review → rigorous multi-stage validation |

Levels come from keyword rules, structural signals (length, file paths, enumerated requirements, code blocks) and task baselines in `scoring-rules.json`. Scores are routing heuristics, not measures of intelligence.

## 2. Bands (hypotheses, configurable in `model-router\config.json`)
| Score | Candidate | Eligible on the tested plan (verified 2026-12-04) |
|---|---|---|
| 0–25 | Haiku 5.5 | yes |
| 26–55 | Sonnet 5.5 | yes |
| 56–80 | Opus 5.5 | yes |
| 81–100 | Fable 5.2 | **no**: needs usage credits, so Opus 5.5 is used and the possible quality limit is disclosed |

## 3. Overrides, in order
1. Invalid input → `clarify`.
2. Risk floor: risk level 3 → at least Sonnet; risk level 4 → at least Opus.
3. Category floor: security → Opus; architecture → at least Sonnet.
4. Low confidence (< 0.65): move up one tier if the score is within 10 points of the band's upper edge or risk ≥ 3. Otherwise keep the tier and note it.
5. Hysteresis: a discretionary change from the previous turn's model needs the score to clear the boundary by ≥ 5 points. Risk and category floors are never damped.
6. Eligibility filter: enabled, available, billing route = subscription, context limit, required capabilities. Take the cheapest eligible model at or above the required tier. If none exists, take the best eligible model below it and set `degraded` (disclosed).
7. Actions: `answer_directly` (fast path), `route`, `decompose` (3 or more deliverables), `require_human_authorization` (risk flags with risk ≥ 3), `clarify_if_material`, `report_limitation`.

## 4. Execution and escalation
- Multi-stage work: build a dependency list, route each stage on its own, hand over only the context each stage needs, run stages one after another by default, and never let two writers touch the same files.
- Per work unit: at most 1 retry on the same model and 2 escalations. Check for side effects before any retry. Stop on billing, sign-in or rate-limit errors and on refusals. De-escalate when the remaining work is routine.
- The launcher (`amr run`) implements this loop, with optional deterministic acceptance checks (`--check`).

## 5. Cost guard
- Subscription OAuth only: launches fail closed if an API key, auth token, cloud provider or gateway is configured, or if extra usage is enabled.
- `--max-budget-usd` (5.0 by default) is a *notional* client-side estimate cap. Pro is a flat fee; this is not a charge.
- No usage savings are claimed without a measured baseline.

## 6. Learning
- Only `verified_launcher` outcomes count. Self-rated confidence and hook recommendations never count.
- `amr learn` writes proposals to `state\proposals.json`; nothing is applied automatically.
- To promote a change: `amr policy snapshot`, edit, `amr test` (all offline fixtures must pass), then keep it. Roll back with `amr policy rollback <version>`.
- Cost and security rules are never changed by learning.

## 7. Privacy
Raw prompts, session IDs and paths are never stored, only salted hashes. Detailed records are kept for 30 days (`amr purge`). Export and delete-all are available from the CLI and the dashboard.
