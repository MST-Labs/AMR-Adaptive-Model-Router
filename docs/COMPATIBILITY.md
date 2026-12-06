# Compatibility matrix

Tested by the maintainer on one computer: Windows 11, Python 3.13, Claude Code 2.1.335, Claude subscription (OAuth login), December 2026. Everything else is unknown. Reports from other setups are very welcome.

| Environment | How AMR activates | What happens | Status |
|---|---|---|---|
| Claude Code CLI (`claude`, `claude -p`) | the `amr-dispatch` mod, every turn | the selected model answers the turn; AMR verifies the model from the API report | Verified |
| Claude Desktop, Code tab | same mod | same | Verified (existing sessions; a brand-new session right after install not separately checked) |
| Claude Code in an interactive terminal | same mod | same | Untested |
| `amr run` / `amr start` | you start them | model chosen before the session starts | Verified (`amr run`) |
| AMR dashboard console | you type a request | background job on the selected model, result collected | Verified |
| Claude Desktop Chat | the chat model may call the `amr` MCP server | delegation to the selected model, result returned | Partial: depends on the chat model choosing to call AMR |
| Cowork | optional plugin package | delegation or recommendation | Untested |
| claude.ai web, mobile apps | optional uploaded skill | recommendation only | Unsupported for execution |
| macOS, Linux | – | installer and paths are Windows-specific | Unsupported (contributions welcome) |

## Languages

The scoring rules recognise English wording and, partly, Dutch wording (for example *vertaal*, *controleer*, *grondig*). Requests in other languages are scored on structure and any English keywords they contain, so they may be routed less accurately. Rules for more languages are welcome.

## Models

| Model tier | Status |
|---|---|
| Haiku, Sonnet, Opus (5.5 family) | Verified live |
| Fable | Unsupported: on the tested plan it needs paid usage credits, which AMR never uses |

Model availability depends on your plan and can change. `model-registry.json` records what was verified and when; `amr status` warns when Claude Code reports a different model for an alias.
