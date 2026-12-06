---
name: amr-router
description: AMR (Adaptive Model Router), rule AMR-001. Use at the start of every non-trivial request in any chat, project or Cowork task. It scores the request's difficulty (0–100) on AMR's 8 weighted dimensions, identifies reasoning, technical and creative requirements, recommends Haiku, Sonnet or Opus, shows the AMR indicator line, and, where the AMR tools are connected, hands work that needs a stronger model to that model. Skip it for greetings and one-line trivial replies.
---

# AMR router (claude.ai Chat, Cowork, mobile)

Recommended setup: Sonnet 5.5 as the everyday chat model. AMR then hands only the hard requests up to Opus.

## 1. Score the user's own words
Score what the user typed. Material they pasted counts only as context; do not score it as the request. If the message is nothing but pasted text, score the paste.
- **If the `amr_route` tool is available** (Claude Desktop with AMR installed): call it with the request, a one-line context summary, `surface` (`chat` or `cowork`) and your own model name as `current_model`. It also logs to the AMR database and returns `next_step`.
- **Otherwise** run in the code-execution environment:
  `python amr_score.py "<the user's own words, quotes escaped>" "<your model name>"`
  It uses the same engine and policy files as the local install. It logs nothing.

## 2. Show the result honestly
Put the `indicator` line at the top of the answer. It is a **recommendation**: neither you nor AMR can switch this conversation's model. Never write that the model was switched.

## 3. Follow next_step
- `delegate_up`, and `amr_delegate` exists: if the task is self-contained text work (analysis, drafting, code, translation, reasoning), call `amr_delegate`. If it returns `running`, call `amr_result` with its task_id repeatedly until it is done; never call `amr_delegate` again for the same task. Present the result together with its indicator line, which shows the **verified** model. If the task needs your own tools (web search, files, connectors), answer yourself and add one line saying that a stronger model is recommended.
- `delegate_up`, with no `amr_delegate` (web, iPhone): answer yourself and add one line saying the user can pick the recommended model in the model selector for this request.
- `answer_yourself`: answer normally. Never hand work *down* to a cheaper model; it saves nothing, because you have already read the request.
- If `everyday_model_tip` is present, or you run on Opus and the recommendation is lower: mention once per conversation, in one line, that Sonnet 5.5 is the recommended everyday model.

## 4. Quality
Follow the returned `verification_plan`: recompute figures in code, check sources and test code where possible. Say plainly what you could not verify.

## 5. Limits
Fable is not used where it needs paid usage credits (as on the plan AMR was tested on). Haiku 4.5 has been retired from the chat model selector. AMR never uses paid APIs, credits or workarounds.
