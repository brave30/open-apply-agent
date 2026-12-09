# ApplyPilot

Run from the project root with the project Python environment. The runtime takes a profile in the existing profile schema and a UTF-8 job description. It uses an OpenAI-compatible chat endpoint serving the grounded Qwen3-8B model and the two specialist checkpoints. Set MODEL_API_KEY if required. Use a trusted endpoint for candidate data. The SQLite database and result file contain candidate information.

    python -m auto_apply.applypilot --profile profiles/dummy.json --job job.txt --endpoint BASE_URL --computer-model GRPO_MODEL --verifier-model SFT_MODEL --form technical --memory answers.sqlite3 --result result.json

Three agents share one blackboard within an application:

1. The resume agent selects relevant experiences and skills and writes one tailored bullet per selected experience, using only facts from that experience.
2. The computer-use agent (GRPO checkpoint) reads the blackboard and the live DOM, picks a field, a tool (fill or select) and a value.
3. The verification agent (SFT checkpoint) reviews every drafted entry against the profile, human answers and selected resume evidence, flags wrong entries and supplies corrections, which are written to the DOM before submission.

The five form choices are general, technical, graduate, location and screening. Each is a local Chromium DOM. When the computer-use agent returns no value or confidence below 0.7, the CLI asks the human once on stdin. The answer is stored in the SQLite persistent memory by candidate and question and reused in later applications. The result contains the blackboard (selected experiences, skills and tailored bullets), the draft, the verifier review, the flagged fields, final DOM values and the sandbox submission receipt.

## Build the specialist checkpoints

Install the project's training extras and the Playwright Chromium browser. Training freezes one NF4 base model and updates rank-8 LoRA adapters. GRPO uses a second copy of the warm-up adapter on that same base. Use --max-steps 1 to measure peak GPU allocation for one update.

Supply JSONL workflows with a form name, blackboard, initial field values in before, and independently labeled answers for every field in expected. Use partially filled forms for step training, completed forms for submit training, and both clean and deliberately erroneous drafts for verifier examples. A blackboard has profile, job, selected_experiences, selected_skills, resume_bullets and human_answers. Keep evaluation workflows separate.

    python -m auto_apply.pilot_training generate-warmup workflow-steps.jsonl traces.jsonl --endpoint TEACHER_URL --teacher ASTRA_MODEL
    python -m auto_apply.pilot_training sft traces.jsonl warmup
    python -m auto_apply.pilot_training grpo workflow-steps.jsonl computer-checkpoint --warmup-adapter warmup
    python -m auto_apply.pilot_training generate-verifier review-workflows.jsonl pairs.jsonl --endpoint TEACHER_URL --teacher ASTRA_MODEL
    python -m auto_apply.pilot_training sft pairs.jsonl verifier-checkpoint

Teacher generation filters demonstrations against live DOM rewards and verifier labels. For each GRPO step eight sampled actions are replayed from the same DOM state. The objective uses within-group standardized rewards and a KL penalty against the warm-up checkpoint.

The live-DOM reward is +1 for a correctly filled field, -0.05 per step, -0.20 for a bad action (broken tool call, failed action or unchanged DOM), +2 for a clean submit and -1 for a submit with errors.

## Produce measured results

Prepare an ordered JSONL manifest. Each record has a result path relative to the manifest and an expected mapping of all field IDs to ground-truth strings. Use independent key-value labels. The evaluation measures draft field accuracy, judge-scored resume consistency and verifier error detection, and the fraction of previously missed field opportunities missed again for the same candidate.

    python -m auto_apply.pilot_evaluation manifest.jsonl --endpoint JUDGE_URL --judge ASTRA_MODEL --output metrics.json
For the prompted baseline pass --baseline and omit both specialist model arguments. Run evaluation separately for baseline and specialized results using the same cases and order.
