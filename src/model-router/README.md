# AMR engine: technical reference

Installation, status and limitations: see the [main README](../../README.md).

## Components

| File | Role |
|---|---|
| `amr_core.py` | scoring (8 weighted dimensions, 0–100), risk flags, model selection policy; no I/O |
| `router.py` | the `amr` command, local database, hook entry point, launcher (`amr run`, `amr start`), health checks |
| `dispatch.py` | decisions and records for the Claude Code dispatch mod (`src/mod/amr-dispatch`) |
| `jobs.py` | background jobs for the dashboard console and Desktop Chat delegation |
| `mcp_server.py` | local MCP server for Claude Desktop Chat (`amr_route`, `amr_delegate`, `amr_result`, `amr_status`, `amr_record`) |
| `usage.py` | reads subscription usage from Claude Code's own `/usage` output; usage gate |
| `modelwatch.py` | records which model each alias resolved to; warns on drift |
| `amr_lab.py` | switched-off prototypes: decomposition and learning from verified turns |
| `bench.py` | offline routing benchmark |
| `dashboard/` | local web dashboard on `127.0.0.1:8765` (standard library server, plain HTML/CSS/JS) |
| `install.py`, `install.ps1`, `uninstall.ps1` | installer with dry run, backups and rollback |
| `config.json` | thresholds, retention, privacy switches, floors |
| `model-registry.json` | models, tiers and the evidence they were verified with |
| `../skills/adaptive-model-router/scoring-rules.json` | the scoring rules (versioned) |

## How a Claude Code turn is routed

1. You submit a prompt. The mod calls `router.py dispatch decide`, which scores your own words (pasted material counts as context) and selects the least resource-intensive eligible model whose tier meets the requirement.
2. The mod adds a short note naming the model that will answer, then sends each request of the turn to that model.
3. If the selected model's request brings no response, the mod retries once on the session's own model and records a fallback.
4. When the turn ends, the mod passes the API's usage report to `dispatch record`, which compares the requested and the answering model, logs the row and shows the verified line.
5. In long conversations (over `max_context_for_downswitch`, default 120k tokens) AMR does not move down a model unless the lower model's cache is still warm, because a switch re-reads the whole conversation.

## Selection policy (summary)

- Score bands (`config.json` → `thresholds`): Haiku 0–25, Sonnet 26–55, Opus 56–80, Fable 81–100 (Fable is disabled where it needs usage credits; the next eligible model is used).
- Minimum tiers for high risk and for security work on a system; Opus for deep-analysis wording.
- `evidence_floor`: when true, a request needs positive evidence of being routine to stay on Haiku.
- Low confidence near a band edge moves one tier up; it never stacks on a floor.
- Naming a model in your request ("use Opus") overrides the selection; `/model` turns routing off for that session.

## Commands

| Command | What it does |
|---|---|
| `amr status` | health checks |
| `amr classify "<text>"` | show the score and decision; no model call |
| `amr run "<text>"` | headless run on the selected model, with model verification |
| `amr start "<text>"` | interactive Claude Code on the selected model |
| `amr dashboard` | open the local dashboard |
| `amr usage` | subscription usage as Claude Code reports it |
| `amr history`, `amr stats`, `amr export` | local records |
| `amr efficiency --report` | measured switches and their cache cost (no savings estimate) |
| `amr pause`, `amr resume` | switch routing off and on |
| `amr policy snapshot \| list \| rollback <version>` | save and restore the routing policy |
| `amr purge`, `amr delete-all --yes`, `amr deletions` | delete records; every deletion is logged |
| `amr test` | offline test suite |

## Data

See [PRIVACY.md](../../PRIVACY.md). Prompts are stored only as salted hashes; records are kept for `retention_days` (30).
