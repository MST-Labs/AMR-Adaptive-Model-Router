# Known limitations

AMR is a public beta. These are the limitations known at release; there are certainly others.

## Routing quality

- **Rule-based scoring.** Difficulty is scored with keyword and structure rules on eight weighted dimensions. It can misjudge unusual wording. On the maintainer's labelled tuning sets it matches the intended tier in most cases, but those sets were used for tuning, so they overstate accuracy. Recall on hard (Opus-level) tasks has **not** been measured on an independent test set.
- **Conservative floor.** With `evidence_floor` on (the shipped default, and the setting used in the live tests), requests with no clear sign of being routine go to at least Sonnet, so some simple questions use Sonnet rather than Haiku. Set `"evidence_floor": false` in `config.json` to route more to Haiku, at the risk of under-routing.
- **Risk flags are keyword-based** and can miss risky requests or flag harmless ones.

## Execution and reporting

- **Model naming after a fallback.** If the selected model's request fails, AMR retries once on the session's own model. The answering model may still name the failed model in its own first line, because the retry reuses the request already built. The line AMR adds after the answer comes from the API report and is correct.
- **Missing opening line.** The answering model sometimes omits its AMR opening line (seen 2 times in 14 live runs, both Sonnet). The verified line after the answer is still added.
- **Switching models costs context.** A new model reads the whole conversation without cache. AMR keeps the current model in long conversations (over about 120k tokens) to limit this, but every switch has a cost.
- **Claude Code's own helper calls** (for example a small Haiku call for titles) are outside AMR's control and appear in usage reports.

## Coverage

- **Chat surfaces.** In Claude Desktop Chat, AMR can only act when the chat model decides to call it. In claude.ai web and mobile chats it can only recommend.
- **Windows only.** The installer and paths assume Windows.
- **Platform changes.** AMR depends on Claude Code's mod, hook and plugin interfaces and on the `/usage` output. Updates to Claude Code or Claude Desktop may break it.
- **Experimental features off.** Task decomposition and learning from results exist as prototypes and are switched off.

## Evidence

- No saving of subscription allowance has been demonstrated. `amr efficiency --report` measures model switches and their cache cost from real use; it does not estimate savings.
- All live evidence comes from one maintainer's computer and a small number of runs (see [TESTING.md](TESTING.md)).
