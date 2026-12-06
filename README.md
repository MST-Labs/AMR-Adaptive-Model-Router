# AMR - Adaptive Model Router

**Status: Experimental / Public Beta (v0.1.0-beta)**

> **⚠ Experimental public beta. Read this before installing.**
>
> - AMR is **under active development**. It has been tested by one maintainer on **one Windows 11 computer**; it needs further testing and independent validation.
> - Some functionality is **incomplete, experimental or platform-dependent**. Bugs, unexpected behaviour and compatibility issues **may occur**, including after Claude Code or Claude Desktop updates.
> - **Review the source code and these instructions before installing.** The installer changes files in your Claude configuration (listed below).
> - **Back up your Claude configuration first** (see step 1 of the installation).
> - Anyone downloading, installing or using AMR does so **at their own risk**. AMR is provided **without warranty of any kind**, as stated in the [MIT License](LICENSE) and subject to applicable law.
> - **AMR itself is free.** Your Claude subscription and any third-party services have their own costs, terms and usage limits. AMR never buys credits or uses paid APIs, but the models it starts do use your subscription allowance.
> - Bug reports, feedback and contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

AMR scores each request you give Claude Code on its difficulty (0–100) and sends it to the least resource-intensive Claude model that should handle it well: **Haiku** for simple work, **Sonnet** for standard work, **Opus** for hard work. In Claude Code it does not just recommend a model: a small Claude Code mod sends the turn to that model, then reads the API's own report of which model answered and shows it.

Everything runs locally. The scoring is deterministic Python rules, not a model call. AMR has no server, telemetry or account of its own.

## What works, and how well we know it

Status words used throughout this repository:

| Status | Meaning |
|---|---|
| **Verified** | Tested live by the maintainer with real Claude sessions; the API's model report matched. |
| **Partial** | Works in tests, with known gaps or limited live evidence. |
| **Experimental** | Code exists but is switched off, or has only offline tests. |
| **Unsupported** | Not possible with the platform today. |

| Feature | Status | Evidence (maintainer's computer, Dec 2026) |
|---|---|---|
| Selected model actually answers the turn (Claude Code CLI, Desktop Code tab) | Verified | 16 of 16 live runs: the API-reported model was the selected model |
| Automatic activation in new Claude Code sessions | Verified | 14 of 14 new headless sessions routed |
| Escalation and de-escalation within one conversation | Verified | Haiku → Opus → Sonnet and Sonnet → Haiku observed live |
| Keeping the current model in long conversations (avoids re-reading a large context on a new model) | Verified | one live run at about 226k tokens |
| One retry on the session model when the selected model's request fails | Verified | 4 of 4 live runs with a deliberately invalid model id |
| Background jobs from the local dashboard console, with automatic result collection | Verified | 2 of 2 live jobs |
| Local dashboard (history, statistics, usage, simulator) | Verified | counts matched the local database |
| Difficulty scoring | Partial | rule-based; 13 of 14 live picks matched the intended tier; not validated on an independent test set |
| The answering model printing its own AMR line correctly | Partial | 12 of 14 printed it; after a fallback the model may name the failed model (the line AMR adds after the answer is correct) |
| Claude Desktop Chat (delegation through the `amr` MCP server) | Partial | works when the chat model chooses to call AMR; that choice cannot be forced |
| Cowork, interactive terminal | Untested | |
| Task decomposition, learning from results | Experimental | prototypes, switched off |
| Saving subscription allowance | Not demonstrated | AMR measures switches and cache cost; it does not claim savings |
| claude.ai web and mobile chats | Unsupported | recommendation only (optional skill), no execution |
| Fable | Unsupported | on the tested plan it needs paid usage credits, which AMR never uses |

Details: [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md), [docs/KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md), [docs/TESTING.md](docs/TESTING.md).

## Requirements

- Windows 10 or 11 (tested on Windows 11 only). Paths and the installer are Windows-specific.
- Python 3.10 or later on PATH (tested with 3.13). No Python packages are needed: AMR uses only the standard library.
- Claude Code (tested with 2.1.335), signed in with a Claude subscription. Mods must be supported by your Claude Code version.
- Optional: Claude Desktop.
- Request languages: English; Dutch partly (see [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md)).

## Supported environments

- **Windows 10 or 11** only (tested on Windows 11). macOS and Linux are not supported yet.
- **Claude Code** CLI and the **Claude Desktop Code tab**: full routing (the selected model answers).
- **Claude Desktop Chat**: delegation when the chat model chooses to call AMR.
- **claude.ai web and mobile**: recommendation only, through an optional skill.

Full matrix: [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md).

## Installation

**1. Back up your Claude configuration.** Open PowerShell (Start menu → type `PowerShell` → Enter) and run:

```powershell
Copy-Item -Recurse "$env:USERPROFILE\.claude" "$env:USERPROFILE\claude-backup-before-amr"
```

If you use Claude Desktop, also copy its `claude_desktop_config.json` somewhere safe: it is in `%APPDATA%\Claude\` or, for newer installs, in `%LOCALAPPDATA%\Claude-Data\claude_<id>\`. The installer makes its own backups too, but a copy of your own is the safest.

**2. Get the code.** Download the repository (green **Code** button → **Download ZIP**, then extract it) or clone it with Git. Open PowerShell in the extracted folder.

**3. Preview what will change (nothing is written):**

```powershell
powershell -ExecutionPolicy Bypass -File src\model-router\install.ps1 -DryRun
```

**4. Install:**

```powershell
powershell -ExecutionPolicy Bypass -File src\model-router\install.ps1
```

**5. Enable the dispatch mod** (this is what makes the selected model do the work in Claude Code):

```powershell
claude plugin marketplace add "$env:USERPROFILE\.claude\model-router\marketplace"
```

```powershell
claude plugin install amr-dispatch@amr-local
```

**6. Fully quit and reopen Claude Desktop** (tray icon → Quit), or start a new Claude Code session.

**7. Check it.** Run `amr status` (the installer puts an `amr.cmd` shim in `%USERPROFILE%\.local\bin`; add that folder to PATH if the command is not found). Then ask Claude Code a simple question: the answer should start with a line such as `AMR | Haiku … | Difficulty 6/100 | Executing`, and a verified AMR line should follow it.

### What the installer changes

| Location | Change |
|---|---|
| `%USERPROFILE%\.claude\model-router\` | AMR code, configuration, local database and backups |
| `%USERPROFILE%\.claude\settings.json` | adds one `UserPromptSubmit` hook (existing hooks kept; backed up first) |
| `%USERPROFILE%\.claude\CLAUDE.md` | appends a marked AMR rules block (existing text kept; backed up first) |
| `%USERPROFILE%\.claude\agents\`, `...\skills\adaptive-model-router\` | AMR worker agents and the AMR skill |
| Claude Desktop `claude_desktop_config.json` | registers the local `amr` MCP server (backed up first) |
| `%USERPROFILE%\.local\bin\amr.cmd` | the `amr` command |
| `dist\` in this folder | optional upload packages (skill, Cowork plugin) |

## Uninstall

```powershell
claude plugin uninstall amr-dispatch@amr-local
```

```powershell
claude plugin marketplace remove amr-local
```

```powershell
powershell -ExecutionPolicy Bypass -File src\model-router\uninstall.ps1
```

The uninstaller removes the hook, the rules block, agents, skill, MCP registration and command. It keeps `%USERPROFILE%\.claude\model-router` (database and backups) unless you add `-PurgeData`. To pause routing without uninstalling: `amr pause` (and `amr resume`).

## Everyday use

- Just use Claude Code. AMR routes each turn automatically.
- Name a model in your request ("use Opus for this") to override AMR, or pick one with `/model`; AMR then stays out of the way.
- `amr dashboard` opens the local dashboard at `http://127.0.0.1:8765`.
- `amr usage` shows your subscription usage as Claude Code reports it. AMR holds back the Opus runs it starts itself when usage is high.
- More commands: `amr --help`, and [src/model-router/README.md](src/model-router/README.md).

## Troubleshooting

| Problem | What to do |
|---|---|
| `amr` is not recognised | The command is in `%USERPROFILE%\.local\bin`. Add that folder to your user PATH, or run `python "%USERPROFILE%\.claude\model-router\router.py" status` instead. |
| `python` is not recognised | Install Python 3.10 or later from python.org and tick **Add python.exe to PATH** in the installer; then open a new PowerShell window. |
| PowerShell says running scripts is disabled | Use the commands exactly as shown, with `-ExecutionPolicy Bypass`; this applies to that one command only. |
| Answers have no AMR line | The dispatch mod is not active. Run `claude plugin list` and check that `amr-dispatch@amr-local` is enabled; if not, repeat installation step 5, then start a new session (Desktop: fully quit and reopen). `amr status` should show `[PASS] AMR-003 dispatch mod enabled`. |
| `amr status` shows `[FAIL] billing guard` | Sign in to Claude Code with your subscription (`claude`, then `/login`). AMR refuses to run model work when an API key (`ANTHROPIC_API_KEY`), Bedrock or Vertex is configured, because that would bill outside your subscription. |
| `amr status` shows the usage reading as unknown or stale | Run `amr usage`. Until a fresh reading exists, AMR holds back the Opus runs and delegations it starts itself. |
| Claude Desktop Chat shows no `amr` tools | Fully quit Claude Desktop (tray icon → Quit) and reopen it. `amr status` shows whether the MCP server is registered. |
| AMR picked the wrong model | Name the model in your request ("use Sonnet for this") or use `/model`. Please report it with the **Routing feedback** issue template. |
| You want your old configuration back | Restore your own backup from installation step 1, or run `python "%USERPROFILE%\.claude\model-router\install.py" --rollback <backup-folder>` with a folder name from `%USERPROFILE%\.claude\model-router\backups` (this restores `settings.json` and `CLAUDE.md`). |
| Something else | Run `amr status`, then open an issue (remove personal details first; see [CONTRIBUTING.md](CONTRIBUTING.md)). |

## Privacy

AMR stores routing records only on your computer, with salted hashes instead of your prompts. It sends nothing anywhere except the normal Claude requests that Claude Code itself makes. See [PRIVACY.md](PRIVACY.md).

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability and what the local dashboard does to protect itself.

## License

[MIT](LICENSE). AMR is an independent community project, not affiliated with or endorsed by Anthropic. "Claude" and the model names are Anthropic's.
