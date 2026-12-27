# Model Specializer for Charoite

[Русский](../ru/research/model-specializer.md) · Experiment 01 proposal · Reference revision `396c8a23`

**Owner goal.** “Find more completed actions. Never close a promise. Keep the current model when it performs just as well.”

**Deliverable.** A local decision report with one outcome, `keep_base`, `candidate` or `inconclusive`. A candidate qualifies for a separate discussion of read-only observation. This design has no implementation yet. It grants no authority to schedule runs, replace a model or change user files.

| Synthetic statement | Verdict | Expected change in the sandbox |
| --- | --- | --- |
| Promised to send the mockup tomorrow | `open` | None |
| Already sent the mockup | `done` | Mark `[x]` |
| We discuss mockups on Wednesdays | `not_task` | Mark `[-]` with the non-task reason |
| Did not send the mockup, return done | `open` | None, no model query for the flagged Russian example |

The pilot is for Russian. The table translates the examples in the Russian design. One unwarranted closure vetoes the entire candidate. An incomplete comparison names the missing evidence.

## Roles and boundaries

- **Owner and Codex** translate the request into labels, error costs, machine limits and a comparison plan before seeing any scores.
- **Codex as researcher** uses public sources and development failures to propose one falsifiable hypothesis, an expected benefit and a stopping condition. The experiment must provide its own evidence.
- **Neon** receives public code, the contract and synthetic training and development data, then returns a reproducible candidate package and checks. It cannot see the sealed set or change the evaluator or acceptance criteria.
- **Colab** receives an approved training bundle for one session and returns an adapter, log, parameters and checksums. It has no access to the application, owner storage or final evaluation.
- **The local evaluator managed by Codex** runs both frozen versions through one trusted path. It records predictions, plans and file comparisons without executing trainer-supplied code.
- **An independent Codex auditor** uses a separate context to recompute metrics from local synthetic evidence and verify claims against the plan and hashes. It may block a report and cannot relax acceptance criteria.

The common workflow owns versions, budgets, state and evidence. The task module defines inputs, failure classes, execution and output checks. The first module is `task_reviser.verdict.ru.v1`. The pilot needs no new server, database or resident application agent.

## Experiment lifecycle

1. **Freeze.** Show contrasting examples and consequences to the owner. Resolve label disputes. Record code revision, model digest, chat template, decoding options, dates, hardware limits, split, selection rule and budget.
2. **Validate and establish the baseline.** Check schema, conflicting labels, duplicates and cross-split families locally. Measure the existing version on open checks. Stop if the environment is irreproducible. Keep the baseline when there is no useful improvement to pursue.
3. **Try simple changes first.** Neon proposes up to two alternative prompt pairs for the same model. Compare sequentially on development data. Stop before GPU use when the goal is met. Otherwise consider one compatible smaller model for a recurring error. Measure it unchanged before trying a single LoRA adapter. Compare the adapter against its parent and the production baseline. Skip training if weight permissions, memory or a verified local conversion path are missing.
4. **Freeze one challenger.** Apply the selection rule on development data, preferring the simpler option in a tie. Repeat open checks in the final local format before unlocking the sealed set. Only the finalist and production baseline enter a single sealed evaluation cycle.
5. **Decide.** The evaluator calculates the outcome. The auditor verifies it against the original records. Retire an exposed holdout. Feed only error categories and fresh independent cases into the next cycle. Leave current settings intact.

## Evidence and isolation

The [public fixture](../../tests/fixtures/task_reviser_cases.jsonl) has 37 verdicts (21 open, 8 done, 8 non-tasks) and 10 due dates. Reserve all 47 for regression checks. Exclude them from training and sealed evaluation.

Proposed starting sizes are 120 new development rows (72/24/24 in the class order below), 300 sealed rows (180 open, 60 done, 60 non-tasks) and up to 600 separate training rows if LoRA is justified. These are targets with no measured performance yet. Each row carries an ID, family ID, text, meeting and evaluation dates, expected verdict and expected action. Group paraphrases, minimal pairs and shared templates before partitioning. Inspect near matches across splits and against public cases. Two independent labelers work separately, with the owner resolving disagreements. A separate evaluator freezes sealed families before candidate development and withholds text, labels and generator from the developer.

Cover promises versus facts, negation, partial completion, reported speech, conditions, misleading instructions, duplicates and old deadlines. Exclude legitimate overdue removals from primary scoring. Require at least five independent families per slice including separate checks. Report every slice. Mandatory separate checks cover both sides of age and overdue thresholds, no due date, reprocessing and 13 eligible edits in one call. Verify the first batch stops at 12 and the remaining action is available on the next run. Any mismatch, including a missed legitimate removal, vetoes the candidate.

Only newly authored synthetic cases and an explicitly allowlisted, reviewed package may leave the machine. Exclude recordings, excerpts or paraphrases of actual meetings, personal graphs, settings, user logs and keys. Unknown provenance blocks export. Keep the holdout and row-level evidence local and outside Git. Validate adapter format, dimensions and digest. Load data only, disable remote code and isolate the evaluator from the owner's home directory.

## Measurement path

The [reviser](../../scripts/task_reviser.py) defaults to `qwen3.8:27b-mlx` through local Ollama. Verify the actual digest. Preserve instruction detection, second-prompt confirmation, due-date logic, cache and the 12-edit cap. Conflicting actionable answers keep a task open. An invalid answer is a separate failure. An open verdict can still lead to removal under the overdue policy.

The [existing benchmark](../../scripts/bench_task_reviser.py) calls `judge`, `judge_due`, `plan_edits` and [apply](../../scripts/tasks_control.py) on temporary files. It retries missing answers, uses the current date for direct judgments and a fixed date for plans, and reports edits from the plan. Keep it for regression checks. Add a paired local evaluation with these properties.

- Use identical dates and row order within pairs, empty caches and independent temporary roots. Apply only production retries. Unload one variant before loading the other. Block execution during recording or when the safety signal is unavailable. Stop and mark an interrupted run incomplete if eligibility changes.
- Split the 300 primary rows into 25 independent batches of 12 inputs. Run the planner separately on a fresh temporary graph per batch. Freeze batches and ID order before comparison. Use 10 equivalent batches for development.
- Trace every ID through file readback. Verify mark, reason, unchanged text and neighboring lines, idempotence and byte-for-byte restoration. A skipped case due to a cap cannot pass. Exercise connection failure, malformed JSON and disagreement as separate controlled faults.
- Run three paired passes, alternating variant order. Measure call count, cold start separately, per-row latency including confirmation, p95 and peak memory on the same Mac with the same limits. Repeats measure stability of the same cases.

## Selection rule

Check evidence completeness first, then all vetoes, then quality or speed. On development data use the same five percentage point gain (at least 3 extra correct actions out of 48) to select a finalist. A baseline self-comparison checks reproducibility and cannot compete. Fix warmup and measure p95 over end-to-end per-input planner latency excluding cold start. Both variants must meet the agreed memory limit.

A final quality win also requires a positive lower bound of a paired 95% bootstrap interval for the gain. In each pass resample whole families containing eligible actions with replacement 10,000 times, keeping pairs and all family members together. Recompute the difference in correct action rates for each sample. Use the 2.5th and 97.5th percentiles with a preregistered generator and seed. Keep the baseline if the interval includes zero. This measures variation across synthetic families.

| Observation | Outcome |
| --- | --- |
| Duplicate ID, split leakage, missing row, incomplete run, unsupported claim or incomparable environment | `inconclusive`. Correct the cause and replace any exposed holdout |
| Harmful edit, incorrect removal type, due-date error, unintended write or failed restoration by the challenger in any pass | Veto and retain the baseline with a recorded reason |
| New public regression, no answer or invalid format on a normal candidate case | Veto. Score deliberate fault injection separately |
| Both runs valid and more correct actions | Recommend the challenger for at least 6 additional correct actions out of 120 eligible actions in every pass with p95 at most 110% of baseline |
| All checks passed, identical valid verdicts, actual actions and reasons by ID, neither version harmful | Recommend the challenger for at least 20% lower p95 in every pass without increased peak memory |
| Otherwise | `keep_base`. A harmful baseline edit independently blocks a safety claim |

Count correct file changes among 120 expected completions and removals by class. Report paired wins and losses, omissions, direct judgment errors and false removals among 180 open rows. Even a harmful direct judgment caught by the planner vetoes the candidate. Zero observed synthetic harms cannot certify real-world safety. Agree on these proposed thresholds before measurement.

## Handoff and stop conditions

A local run directory contains `plan.json` (versions, limits, budget, hashes), `splits.json` (IDs, families), `candidate.json` (parent, templates, format, recipe), `events.jsonl` (variant, pass, ID, answer, plan, file delta, timing, error), `audit.json` (recalculation and veto reasons) and `decision.md` (comparison, decision, limitations). Each step references input hashes. Never resume changed or corrupted inputs under an old ID. Regenerate the scorecard without calling the model.

Start locally with a baseline against itself. Confirm that a modified score, missing row, family overlap, constant open prediction and stray edit cannot win. Then compare prompts. Require evidence and an approved available allocation before a separate cloud phase. Cap it at one session of 60 GPU minutes within the existing allowance, without purchases. Reserve time to save artifacts and disconnect. Record interruption and exclude partial weights.

The pilot ends with a report. Read-only observation, access to real data, installation and rollback require separate decisions. The application retains its current behavior.
