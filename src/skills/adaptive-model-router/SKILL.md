---
name: adaptive-model-router
description: AMR (Adaptive Model Router). Use when an "[AMR t-…]" note appears in context, when planning a multi-stage project whose stages should run on different models, when a worker result fails its checks and escalation is being considered, or when the user asks which model should handle a task or asks about AMR, routing, the AMR dashboard or `amr` commands.
---

# Adaptive Model Router (AMR)

AMR scores each request on eight weighted dimensions (0–100). It then picks the least resource-intensive model the Pro subscription can run that meets that score. Detailed policy: [routing-policy.md](routing-policy.md). Scoring rules: [scoring-rules.json](scoring-rules.json). Engine: `%USERPROFILE%\.claude\model-router\router.py`.

## What is real and what is not
- The `UserPromptSubmit` hook classifies each prompt and adds one `[AMR …]` note. **It cannot change the model already answering this turn.** It only recommends.
- Real model selection inside a session happens by **delegating a work unit** to a worker agent. Each worker's frontmatter pins its model: `haiku-worker`, `sonnet-worker` and `opus-worker`.
- Real **pre-dispatch** selection happens only through the launcher (`amr run "…"` or `amr start "…"`), which passes `--model` to a new Claude Code process.
- Fable is **not eligible**. On the plan AMR was tested on it is billed to paid usage credits (verified 2026-12-04). Never use it, and never suggest enabling credits.
- Never claim a model switch without evidence. The controller's own model is in its system prompt. A worker's model is "configured", not verified, unless metadata shows it.

## How to act on an `[AMR …]` note
1. **Fast path or simple turn:** answer directly. Spawn no agents.
2. **Recommended tier ≤ your own model's tier:** do the work yourself. Delegating down pays off only for large, routine, separable work, such as bulk translation or extraction.
3. **Recommended tier > your tier:** delegate the substantive work unit to the named worker. Pass the objective, acceptance criteria and only the context it needs. Then check its output.
4. **action = decompose:** split the work into stages (use `task-decomposer` if it is large), then route each stage on its own with `amr classify "<stage>"`.
5. **action = require_human_authorization:** get explicit user approval before any external, financial, publishing or irreversible action. Model choice never replaces permission.
6. **clarify / clarify_if_material:** ask one focused question only if the answer would change the result.
7. If the indicator setting is on, start the reply with the one line the note gives. Fill in your real model name; never invent one.

## Escalation (per work unit)
Use deterministic checks first: tests, lint, recomputation in code, source checks. On failure, retry once on the same model, then escalate one tier, with at most 2 escalations. First check whether a failed attempt already made changes. Stop on billing, sign-in or rate-limit errors and on safety refusals; never route around them. De-escalate when what remains is routine. Ignore score changes smaller than the 5-point hysteresis margin.

## Other surfaces (same engine, config and database)
- Claude Desktop Chat and local Cowork sessions use the `amr` MCP server (`model-router\mcp_server.py`). `amr_route` gives a recommendation only. `amr_delegate` gives genuine execution on the routed model through `claude -p`, with the model verified; long runs return `running`, and `amr_result` fetches the result.
- claude.ai web and iPhone chats use the uploaded account skill `amr-router`, built into `dist\amr-router-skill.zip` by the installer. It gives a recommendation only.

## Commands (PowerShell or Command Prompt; `amr` is on the PATH)
`amr classify "text"`, `amr run "text" [--dry-run] [--check "python -m pytest -q"]`, `amr start "text"`, `amr status`, `amr pause`, `amr resume`, `amr dashboard`, `amr history`, `amr stats`, `amr export`, `amr purge`, `amr learn`, `amr policy snapshot|list|rollback <v>`, `amr test`.
From Bash, use: `python "$USERPROFILE/.claude/model-router/router.py" <command>`.

## Never
Never use paid API keys, usage credits, gateways or account rotation. Never alter permission prompts. Never store raw prompts. Never route AMR's own internal calls: they carry `AMR_INTERNAL=1` or `<!-- amr-internal -->`.
