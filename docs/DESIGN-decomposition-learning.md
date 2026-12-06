# Design note: stage decomposition, multi-model collaboration and learning (prepared, not activated)

Version 1.6.0, 5 December 2026. Nothing in this note is switched on.

## 1. State
| Part | Module | Flag in `config.json` | Default | Effect when on |
|---|---|---|---|---|
| Decomposition | `amr_lab.decompose` | `decompose.enabled` | `false` | prints a stage plan with a model per stage; dispatches nothing |
| Learning from verified turns | `amr_lab.learn_dry_run` | `learning.use_verified_turns` | `false` | prints groups and proposals; writes nothing |

Neither dispatch, the hook nor the MCP server imports `amr_lab`. Commands: `amr lab decompose "<request>"`, `amr lab learn`.

## 2. Decomposition
a. Prototype scope: only an explicit list of two or more items, at most `decompose.max_stages` (default 8). Free prose is not split.
b. Each stage is scored on its own words, so a stage that depends on the others can be under-scored. A real version has to pass the shared context and the earlier results to each stage.
c. Before activation: stage dependencies, an acceptance check per stage, a stop rule on failure, and a limit on added allowance.

## 3. Multi-model collaboration
a. Intended shape: the main conversation keeps one model per turn; separable stages run as general-purpose subagents, which the mod already routes on their brief.
b. Not prototyped: handing results between stages, independent review by a second model, parallel stages.
c. Cost risk: each first use of a model in a conversation writes new cache. The efficiency review has to show that this is acceptable before stages multiply it.

## 4. Learning
a. `amr learn` (live since 1.0) reads launcher outcomes only and has produced no proposal.
b. A verified dispatch turn proves which model answered. Its outcome `success` does not show that the answer was right. The prototype therefore takes quality samples only from `amr feedback <task_id> success|failure`.
c. Fallback and failure counts are reported as execution reliability, not as answer quality.
d. A proposal needs 20 judged turns in one category and model with more than 30 % failures. It only ever proposes a higher tier and always needs the user's approval. No lower tier is proposed from unjudged turns.
e. Without feedback the prototype proposes nothing, by design.

## 5. Activation criteria (decided at the efficiency review, on or after 12 December 2026)
1. The week's report shows routed turns on more than one model and an acceptable failure and fallback count.
2. Cache written on switch turns is judged acceptable by the user.
3. For learning: enough turns carry feedback to reach the sample minimum in at least one group.
4. The user approves each flag separately. Rollback is setting the flag to `false`.
