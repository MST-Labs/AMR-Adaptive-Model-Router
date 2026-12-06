# Release audit: privacy and security (0.1.0-beta)

Performed before the first public release, December 2026. This is the public summary; it contains no data from the maintainer's environment.

## Scope

All files tracked by Git in this repository and the complete Git history (a single initial commit), including hidden files and commit metadata.

## What was done

1. **Allowlisted export.** The public repository was built from an explicit list of source folders. Private material never entered it: local databases, runtime state, logs, backups, raw live-test data, transcripts, build archives and the maintainer's working notes.
2. **Sanitization.** Personal names, folder paths, subscription details, location references and names of unrelated private projects were removed from code comments, examples, test fixtures, scoring keywords and documentation. The rules text the installer adds to `CLAUDE.md` was rewritten as a neutral template.
3. **Neutral Git identity.** The commit uses a neutral author (`AMR contributors <noreply@example.invalid>`), a fixed timestamp and no signature.
4. **Scanners**, each first checked against a planted fake token (both detected it):

| Tool | Version | Target | Result |
|---|---|---|---|
| Gitleaks | 8.30.1 | working tree (`gitleaks dir`) | no leaks |
| Gitleaks | 8.30.1 | Git history (`gitleaks git`) | no leaks |
| TruffleHog | 3.100.1 | working tree (`filesystem`, no verification) | 0 findings |
| TruffleHog | 3.100.1 | Git history (`git`, no verification) | 0 findings |
| Custom script | – | tree, every blob in history, commit metadata, `.git/config` | see below |

TruffleHog ran with `--no-verification`, so no candidate secret was sent to any service.

The custom script looked for: the maintainer's user and computer names, e-mail addresses, Windows and Git Bash user paths, IPv4 addresses, VPN references, names of unrelated projects, subscription tier, location names, credential formats and references to private workspace files. Final result: no findings. (An earlier run flagged a Dutch test sentence because it named the Dutch language; it was replaced, although it contained no personal data.)

One earlier Gitleaks finding was a false positive (a test variable named `secret` holding a made-up phrase); it was renamed.

5. **Clean-room test.** A fresh clone passed the offline test suite (259/259). It was installed into an empty temporary Windows profile and uninstalled again with `-PurgeData`: the installer changed only the documented files, and the uninstaller restored `settings.json` and the Claude Desktop configuration to their original content.

## Licence and third-party components

- AMR is released under the MIT License, whose "as is" clause disclaims warranties and limits liability.
- The Python code uses only the Python standard library (PSF licence; nothing is bundled).
- The dispatch mod uses only the Claude Code mod API provided by the user's own Claude Code installation; no Anthropic code is included.
- The dashboard uses no external libraries, fonts or CDNs.
- The scanners used for this audit are not part of the repository.

## Residual risks

- Anyone can fork or archive a public repository; anything published cannot be fully withdrawn.
- Future commits must be checked the same way; `.gitignore` alone is not a safeguard.
- Users who paste logs into issues may expose their own paths or prompts; the issue templates warn about this.
