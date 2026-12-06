# Privacy

AMR is a local tool. It has no server, no account, no analytics and no telemetry.

## What AMR stores, and where

Everything stays on your computer, in `%USERPROFILE%\.claude\model-router\`:

| Data | Contents | Kept for |
|---|---|---|
| `performance.db` | one row per routed request: time, salted hash of the prompt and session, category, scores, selected and API-reported model, token counts, outcome | 30 days by default (`retention_days` in `config.json`); `amr purge` and `amr delete-all` remove rows |
| `state\salt` | a random value used to hash prompts and session ids; it never leaves your computer | until you uninstall with `-PurgeData` |
| `state\` (other files) | short-lived follow-up memory, usage readings, background-job records | job request texts are removed when the job finishes; results after 24 hours |
| `state\deletions.jsonl` | a log of every deletion of routing records (time, source, row count) | until you delete it |
| `backups\` | copies of your `settings.json`, `CLAUDE.md` and Claude Desktop configuration made before AMR changed them | until you delete them |

AMR does **not** store your prompts, answers or file paths in its database (`store_raw_prompts` and `store_paths` are `false`). Background jobs from the dashboard console keep the request text only while the job runs.

## What AMR sends

AMR itself sends nothing over the network. The models it selects are reached through your own Claude Code installation, exactly as if you had chosen that model yourself; those requests are governed by Anthropic's terms and privacy policy. `amr usage` runs Claude Code's own local `/usage` command.

The dashboard listens only on `127.0.0.1` (your own computer).

## Removing your data

- Delete routing records: `amr delete-all --yes`.
- Remove AMR and all its local data: `uninstall.ps1 -PurgeData`. This leaves one small file, `%USERPROFILE%\.claude\model-router-deletions.jsonl`, recording when the purge happened; delete it by hand if you wish. Empty `agents` and `skills` folders may also remain.

## Sharing logs in bug reports

Before you paste output from `amr status`, `amr history` or the dashboard into an issue, check it for your Windows user name, folder paths and anything else personal, and remove it. See [CONTRIBUTING.md](CONTRIBUTING.md).
