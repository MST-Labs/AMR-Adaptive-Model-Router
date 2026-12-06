# Security policy

AMR is an experimental public beta. Please review the code before installing it.

## Reporting a vulnerability

Please **do not** open a public issue for a security problem. Use GitHub's private vulnerability reporting instead: on the repository page, **Security** tab → **Report a vulnerability**. Include the AMR version (`amr status`), your Windows and Claude Code versions, and steps to reproduce. Leave out personal data, tokens and credentials.

There is no paid support and no guaranteed response time; reports are handled on a best-effort basis.

## Supported versions

Only the latest release on the default branch receives fixes.

## Security design, in short

- **No credentials.** AMR never stores or asks for API keys, passwords or tokens; it only checks whether variables such as `ANTHROPIC_API_KEY` are set. It refuses to run model work when Claude Code reports an API key, Bedrock/Vertex or overage billing instead of the subscription (`billing_guard`).
- **No paid routes.** AMR uses only models covered by your subscription; it never buys credits or calls paid APIs.
- **Local dashboard.** Bound to `127.0.0.1`; checks the `Host` and `Origin` headers (against DNS rebinding and cross-site requests); every state-changing request needs the custom header `X-AMR: 1`; deleting records needs typed confirmation. The console's model runs have no tools, so they cannot read your files.
- **Risky requests.** Requests that look destructive, financial or credential-related are flagged; high-risk ones need explicit confirmation in the console and in `amr run` (`--authorized`). This is keyword-based and will not catch everything.
- **Configuration changes are backed up** before the installer edits them, and `install.py --rollback <backup>` restores them.
- **No third-party dependencies.** The Python code uses only the standard library; the mod uses only the Claude Code mod API.

## Scans run before release

Gitleaks and TruffleHog found no secrets in the files or Git history of this repository at release time, and a custom scan found no personal paths, names or e-mail addresses. Details: [docs/RELEASE-AUDIT.md](docs/RELEASE-AUDIT.md).
