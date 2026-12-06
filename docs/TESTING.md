# Testing

## Offline tests (anyone can run them)

```powershell
python src\model-router\router.py test
```

These tests make **no model calls** and run against a temporary copy of the configuration, so they do not touch an existing installation. A fake `claude` executable stands in for Claude Code. At release, the suite passes in full from a fresh clone.

The mod has its own tests:

```powershell
claude plugin test src\mod\amr-dispatch
```

Routing benchmark (labelled example requests, no model calls):

```powershell
cd src\model-router
python bench.py --split all
```

The `benchmark_sealed*.json` sets are meant for final checks only; tuning rules on them makes them worthless as independent evidence (both have already been used by the maintainer, so they are no longer independent).

## Live tests by the maintainer (summary)

Run in December 2026 on one Windows 11 computer with Claude Code 2.1.335 and a Claude subscription. Evidence per run: the API's `modelUsage` report from Claude Code and AMR's own record. Raw logs are not published, because they come from a private environment; the figures below are complete for the runs made.

| Check | Result |
|---|---|
| Selected model = model reported by the API | 16 of 16 runs |
| Activation in new Claude Code sessions | 14 of 14 |
| Escalation in one conversation (simple → hard) | observed (Haiku → Opus) |
| De-escalation in one conversation | observed (Opus → Sonnet, Sonnet → Haiku) |
| Long conversation kept on its model (about 226k tokens) | 1 of 1 |
| Retry on the session model after a failed request (invalid model id) | 4 of 4 |
| Correct model name in the model's own first line after such a retry | 0 of 3 (known limitation) |
| AMR opening line printed by the answering model | 12 of 14 |
| Dashboard background jobs completed and collected | 2 of 2 |
| Dashboard counts equal to database counts | yes |

Example requests of the kind used (synthetic examples, not the exact test log):

| Request | Typical selection |
|---|---|
| "What is the capital of Portugal?" | Haiku |
| "Translate 'thank you for your patience' into Dutch and German" | Haiku |
| "Write a Python function that checks whether a string is a palindrome, with three unit tests" | Sonnet |
| "My web app returns 500 only when two users upload a file at the same time; walk me through likely causes" | Sonnet |
| "Design the architecture for a fault-tolerant distributed job scheduler with exactly-once execution across five nodes" | Opus |

These numbers are small and come from one setup. They show that the mechanism works, not how well AMR routes in general or whether it saves allowance.

## Help wanted

- Independent test sets: requests labelled with the model a careful human would choose, written without looking at AMR's rules.
- Results from other Windows setups, Claude Code versions and plans.
- macOS and Linux support.
