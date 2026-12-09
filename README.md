# ApplyPilot

**Specialization Over Scale: Achieving Frontier-Level Job Application Automation with Post-Trained, Memory-Augmented 8B Multi-Agent Pipelines**

AMS 691 final project — Tanish Malekar, Kevin Chaudhari, Brave Desai

## Gap statement

Commercial job application tools rely on either rule-based heuristics or agents based on general-purpose LLMs, and both fall short. We built our own baseline, a general LLM agent on Qwen3-8B, and it failed too.

## Baseline: no post-training, no memory

The baseline runs three prompted Qwen3-8B stages on a candidate profile and job description and submits the form as filled:

1. **Resume** — tailors resume bullets.
2. **Computer-use** — fills the form with DOM tools.
3. **Verification** — checks the entries.

What goes wrong:

| Stage | Metric | Failure |
| --- | --- | --- |
| Resume vs. form | Consistency (LLM judge, out of 5) | Resume and form answers picked different experiences and prioritized different skills for the same role. |
| Computer-use | Field accuracy (exact match) | Failed to identify fields, select the right tools, or enter the correct information. |
| Verification | Error detection (LLM judge, out of 5) | Treated academic experience as professional, or double-counted overlapping roles. |

## Deliverables

| What went wrong | How we fix it |
| --- | --- |
| Resume and form contradict each other | **Shared State** gives every agent the same selected experiences and skills. **Persistent Memory** keeps human answers. |
| Computer-Use Agent fills fields wrong | Qwen3-8B post-trained via **GRPO** with a live-DOM reward. |
| Verifier misses factual errors | Qwen3-8B fine-tuned by **SFT** on LLM-generated pairs. |

Other deliverables: evaluation on a custom benchmark / sandbox, testing on real ATS platforms (remaining), and the report (remaining).

## System architecture

Three specialized agents share one state and one memory.

```
Candidate profile + job description
        │
        ▼
 1 · RESUME AGENT            2 · COMPUTER-USE AGENT          3 · VERIFICATION AGENT
 Qwen3-8B, grounded          Qwen3-8B (GRPO trained)         Qwen3-8B (SFT trained)
 Picks and aligns            Finds field, picks tool,        Flags and fixes
 experience bullets          enters value                    factual errors
        │                           │                               │
        └──────── read / write ─────┴───────────────────────────────┘
                                    │
        SHARED STATE BLACKBOARD — within one application
        Selected experiences · Selected skills
                                    │
        PERSISTENT MEMORY — across applications              ATS DOM SANDBOX
        SQLite store of the user's answers                   5 form types
                                                             ← verified entries submitted
 HUMAN (HITL): asked once if unknown or confidence < 0.7
```

- **Resume Agent** — selects the relevant experiences and skills and writes one tailored bullet per selected experience, grounded in that experience.
- **Computer-Use Agent** — reads the blackboard and the live DOM, finds a field, picks a tool (fill or select) and enters the value.
- **Verification Agent** — reviews every entry against the profile, human answers and selected resume evidence, checks overlapping dates and academic versus professional experience, flags errors and fixes them before submission.
- **Human in the loop** — asked once when a value is unknown or confidence is below 0.7.
- **Shared State Blackboard** — within one application, every agent reads and writes the same selected experiences, skills and resume bullets.
- **Persistent Memory** — a SQLite store of the user's answers, updated whenever a human fills in a field the agent didn't know, and reused across applications.
- **ATS DOM Sandbox** — five form types: general, technical, graduate, location and screening.

## GRPO: training the Computer-Use Agent

1. **Warm-up** — SFT warm-up learns the JSON tool-call format from successful teacher traces.
2. **Sample & score** — 8 attempts per step. Each attempt runs in the sandbox and is scored by what changed in the live DOM.
3. **Update** — reinforce better attempts: compare each attempt to the group average. A KL penalty keeps the model close to the warm-up.

Reward, scored on what changes in the live browser:

| Reward | Event |
| --- | --- |
| +1 | Correct field — filled right in the live DOM |
| −0.05 | Each step — keeps the path short |
| −0.20 | Bad action — broken tool call, failed action, or DOM unchanged |
| +2 | Clean submit (−1 if submitted with errors) |

## Evaluation

| Metric | How it is measured |
| --- | --- |
| Resume and form consistency | LLM judge, out of 5 |
| Computer-Use Agent accuracy | Exact match of field values |
| Verification Agent error detection | LLM judge, out of 5 |
| Recurring errors | Fraction of previously missed fields missed again for the same candidate |

## Novelty over existing solutions

1. **Specialized models** — frontier-level performance at a fraction of the cost.
2. **Shared memory** — keeps the resume and form agents consistent.
3. **Persistent memory** — keeps updating with data the agent could not fill.
4. **Verification agent** — checks, flags and fixes errors before submitting.

## How we used AI to build ApplyPilot

- **AI-written plans, human-refined** — AI wrote the plans; we read and refined them meticulously.
- **Test-driven development** — tested manually, and automatically with written tests.
- **AI-generated training data** — LLMs produced the SFT pairs and the warm-up traces.
- **AI as the judge** — an LLM judge scored consistency and error detection.

## Usage

Run the pipeline against an OpenAI-compatible endpoint serving Qwen3-8B and the two specialist checkpoints:

```bash
python -m auto_apply.applypilot --profile profiles/dummy.json --job job.txt --endpoint BASE_URL \
  --computer-model GRPO_MODEL --verifier-model SFT_MODEL --form technical \
  --memory answers.sqlite3 --result result.json
```

Use `--baseline` to run the prompted Qwen3-8B baseline. Training (`auto_apply.pilot_training`) and evaluation (`auto_apply.pilot_evaluation`) are described in [docs/applypilot.md](docs/applypilot.md).

## Repository

github.com/brave30/open-apply-agent
