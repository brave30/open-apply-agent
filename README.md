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

Other deliverables: evaluation on a custom benchmark / sandbox, the final report, and testing on real ATS platforms (remaining).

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

The step cost applies to every action, so a correct fill scores +0.95 and a bad action −0.25. The reward is read from the browser, not from the model's own claims.

Training details (`auto_apply/pilot_training.py`):

- **Warm-up data** — a teacher model proposes actions for partially filled forms; only traces with a positive live-DOM reward are kept.
- **Group sampling** — 8 attempts per step at temperature 0.8 (up to 256 new tokens), each replayed from the same restored DOM state.
- **Objective** — advantage is the attempt's reward minus the group mean, divided by the group standard deviation; KL penalty β = 0.04 against a frozen copy of the warm-up adapter.
- **Model** — one frozen 4-bit NF4 Qwen3-8B base (double quantization, bfloat16 compute, gradient checkpointing) with LoRA adapters: rank 8, alpha 16, no dropout, on `q_proj` and `v_proj`.
- **Optimizer** — AdamW, learning rate 1e-6, one epoch.

## SFT: training the Verification Agent

A teacher LLM reviews sandbox drafts: clean drafts and copies with deliberately planted errors, such as an invented ten-year leadership role or a wrong city. A review is kept only if its corrected values match the independent labels for every field. The verifier adapter is trained on these (draft, review) pairs with next-token SFT, using the same QLoRA setup as above.

## Evaluation

| Metric | Definition | How it is measured |
| --- | --- | --- |
| Resume and form consistency | Agreement between the tailored resume and the form answers | LLM judge, 1–5 |
| Computer-Use Agent accuracy | Share of fields whose drafted DOM value equals the label | Exact match |
| Verification Agent error detection | How well the verifier finds and fixes wrong entries | LLM judge, 1–5 |
| Recurring errors | Share of fields missed earlier for a candidate that are missed again | Per-candidate error history |

The judge sees the blackboard, draft, verifier review, final values and labels; a score outside 1–5 rejects the run. Baseline and ApplyPilot runs use the same cases in the same order.

## Code map

| Component | File (function) | What it does |
| --- | --- | --- |
| Sandbox forms | `auto_apply/applypilot.py` (`FIELDS`, `FORMS`, `render_form`) | Five form types built from 8 stable question keys and three control types (text input, text area, select) |
| Orchestrator | `auto_apply/applypilot.py` (`run`, `main`) | Runs the resume, computer-use and verification stages; `--baseline` runs the prompted model with no shared state or memory |
| Resume Agent | `auto_apply/applypilot.py` (`RESUME`, `run`) | Selects experiences and skills and writes bullets; rejects unknown indices or skills, duplicates and a bullet count that does not match |
| Computer-Use Agent | `auto_apply/applypilot.py` (`POLICY`, `apply_action`) | One JSON action with a confidence; the tool must match the control type |
| Verification Agent | `auto_apply/applypilot.py` (`VERIFY`, `run`) | Per-field corrections and reasons, flagged fields, DOM write-back and read-back before submit |
| Persistent Memory | `auto_apply/applypilot.py` (`human_answer`) | SQLite table `answers(candidate, field, answer)`; asks once, then reuses |
| Training | `auto_apply/pilot_training.py` | `generate-warmup`, `generate-verifier`, `sft` and `grpo` stages; live-DOM reward (`score`) |
| Evaluation | `auto_apply/pilot_evaluation.py` | Field accuracy, LLM-judge scores and recurring-error rate per candidate |
| Pilot data | `scripts/build-specialist-pilot.py` | Builds candidate-disjoint train and test workflows |
| Tests | `tests/test_applypilot_architecture.py` | Memory asked once per candidate, reward values, agent handoffs on all five forms |

One application, step by step: the profile is loaded and validated and unverified answers are removed; the resume agent's validated selections and bullets form the blackboard, together with stored human answers for this candidate; the form is rendered in a local Chromium page; the computer-use loop snapshots the DOM, asks for one action on a remaining field, asks the human if needed and applies the action; the verifier reviews the draft, corrections are written and read back, and the form is submitted. The result JSON stores the blackboard, draft, verifier review, flagged fields, final DOM values and submission status.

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

## Setup

- Python 3.10 or later (CI uses 3.12).
- Pipeline: `pip install -e .[test]`, then `python -m playwright install chromium`. Set `APPLYPILOT_BROWSER_CHANNEL=chrome` to use an installed Chrome.
- Training: `pip install -e .[training]` (PyTorch, Transformers, PEFT, bitsandbytes, Accelerate) and a CUDA GPU.
- Inference: any OpenAI-compatible endpoint such as vLLM, or Ollama (structured JSON decoding is used for `qwen3:` models). Set `MODEL_API_KEY` if the endpoint requires one. Inference runs at temperature 0.

## Usage

Run one application against an endpoint serving Qwen3-8B and the two specialist checkpoints:

```bash
python -m auto_apply.applypilot --profile profiles/dummy.json --job job.txt --endpoint BASE_URL \
  --computer-model GRPO_MODEL --verifier-model SFT_MODEL --form technical \
  --memory answers.sqlite3 --result result.json
```

`--form` is one of `general`, `technical`, `graduate`, `location` or `screening`. Use `--baseline` (without the specialist models) to run the prompted Qwen3-8B baseline.

Build the specialist checkpoints:

```bash
python -m auto_apply.pilot_training generate-warmup workflow-steps.jsonl traces.jsonl --endpoint TEACHER_URL --teacher TEACHER_MODEL
python -m auto_apply.pilot_training sft traces.jsonl warmup
python -m auto_apply.pilot_training grpo workflow-steps.jsonl computer-checkpoint --warmup-adapter warmup
python -m auto_apply.pilot_training generate-verifier review-workflows.jsonl pairs.jsonl --endpoint TEACHER_URL --teacher TEACHER_MODEL
python -m auto_apply.pilot_training sft pairs.jsonl verifier-checkpoint
```

`--max-steps 1` runs a single update and prints peak GPU memory, to check that training fits on a given GPU.

Score saved runs:

```bash
python -m auto_apply.pilot_evaluation manifest.jsonl --endpoint JUDGE_URL --judge JUDGE_MODEL --output metrics.json
```

Input formats and further detail are in [docs/applypilot.md](docs/applypilot.md).

## Included artifacts

- `artifacts/specialist-pilot/` — a candidate-disjoint pilot set (25 action steps, 25 warm-up traces, 7 verifier pairs, 5 test workflows) and three QLoRA adapters (warm-up, computer, verifier).
- `artifacts/q8-live/` — a run of the full pipeline on all five forms with a quantized Qwen3-8B, a scripted human and its SQLite memory.

## Scope

ApplyPilot runs in the local ATS DOM sandbox. Testing on real ATS platforms is the remaining deliverable.

## Repository

github.com/brave30/open-apply-agent
