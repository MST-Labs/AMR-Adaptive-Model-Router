# Changelog

## 0.1.0-beta (unreleased): first public experimental release

Engine version 1.6.1, scoring rules 1.6.1, dispatch mod 1.6.2. Summary of what this first public version contains:

- Deterministic difficulty scoring (8 weighted dimensions, 0–100) and model selection across Haiku, Sonnet and Opus, with risk and security floors and an optional evidence floor.
- Claude Code dispatch mod: the selected model answers each turn; the answering model is verified from the API report; one retry on the session model when the selected model's request fails.
- Context-aware switching: no down-switch in long conversations unless the lower model's cache is still warm.
- Local dashboard with console (background jobs), history, statistics including cache tokens, usage view and simulator.
- Claude Desktop Chat support through a local MCP server (delegation when the chat model calls AMR).
- Subscription safety: usage gate based on Claude Code's own `/usage`, billing guard against API-key and cloud routes, no paid features.
- Installer with dry run, backups and rollback; policy snapshots and rollback; deletion log.
- Prototypes, switched off: task decomposition and learning from verified results.

Known limitations: [docs/KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md).
