"""Supervised warm-up, verifier SFT and live-browser group-relative policy training."""
import argparse
import json
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

from .applypilot import launch_browser, FORMS, POLICY, VERIFY, apply_action, chat, instruction, render_form, snapshot

# Live-DOM reward: every step costs STEP; a bad action is a broken tool call, a failed action or an unchanged DOM.
STEP, BAD_ACTION, CORRECT_FIELD, CLEAN_SUBMIT, ERROR_SUBMIT = -0.05, -0.20, 1, 2, -1

def restore(page, workflow):
    keys = FORMS[workflow["form"]]
    page.set_content(render_form(keys))
    for key, value in workflow.get("before", {}).items():
        control = page.locator("#" + key)
        if control.evaluate("n => n.tagName") == "SELECT":
            control.select_option(label=value)
        else:
            control.fill(value)
    return snapshot(page)


def score(page, workflow, raw):
    before = restore(page, workflow)
    expected = workflow["expected"]
    try:
        action = json.loads(raw.split("</think>")[-1].strip())
        if action.get("tool") == "submit":
            page.get_by_role("button").click()
            clean = all(f["value"] == expected[f["field"]] for f in snapshot(page))
            submitted = page.locator("form").get_attribute("data-submitted") == "1"
            if not submitted:
                return STEP + BAD_ACTION
            return STEP + (CLEAN_SUBMIT if clean else ERROR_SUBMIT)
        apply_action(page, action, expected)
        after = snapshot(page)
        if after == before:
            return STEP + BAD_ACTION
        changed = next(f for f in after if f["field"] == action["field"])
        return STEP + CORRECT_FIELD * (changed["value"] == expected[action["field"]])
    except (ValueError, KeyError, TypeError, AttributeError, Error):
        return STEP + BAD_ACTION


def policy_prompt(row, dom):
    remaining = [f["field"] for f in dom if not f["value"]]
    task = POLICY if remaining else 'Return {"tool":"submit"} when complete.'
    return instruction(task, row["blackboard"], dom=dom, remaining=remaining)


def prepare(args, rows, page):
    with args.output.open("x", encoding="utf-8") as out:
        for row in rows:
            dom = restore(page, row)
            state = dict(row["blackboard"])
            if args.stage == "generate-verifier":
                state["draft"] = dom
                prompt = instruction(VERIFY, state)
            else:
                prompt = policy_prompt(row, dom)
            answer = chat(args.endpoint, args.teacher, prompt)
            if args.stage == "generate-warmup" and score(page, row, json.dumps(answer)) <= 0:
                continue
            if args.stage == "generate-verifier":
                entries = answer.get("entries", {})
                if set(entries) != set(row["expected"]) or any(
                    entries[k]["value"] != v for k,v in row["expected"].items()
                ):
                    continue
            out.write(json.dumps({"prompt":prompt,"answer":answer}) + "\n")


def train(args, rows, page):
    import torch
    if not hasattr(torch, "cuda") or not torch.cuda.is_available():
        raise RuntimeError("Specialist training requires a CUDA-enabled PyTorch installation.")
    from peft import LoraConfig, PeftModel, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    device = "cuda"
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    tokenizer = AutoTokenizer.from_pretrained(args.model)
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                               bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=dtype)
    torch.cuda.reset_peak_memory_stats()
    base = AutoModelForCausalLM.from_pretrained(args.model, quantization_config=quant,
                                                device_map={"":0}, torch_dtype=dtype)
    base.config.use_cache = False
    base = prepare_model_for_kbit_training(base, gradient_checkpointing_kwargs={"use_reentrant":False})
    grpo = args.stage == "grpo"
    if grpo:
        policy = PeftModel.from_pretrained(base, args.warmup_adapter, is_trainable=True)
        policy.load_adapter(args.warmup_adapter, adapter_name="anchor", is_trainable=False)
        policy.set_adapter("default")
    else:
        config = LoraConfig(r=8, lora_alpha=16, lora_dropout=0, target_modules=["q_proj","v_proj"],
                            task_type="CAUSAL_LM")
        policy = get_peft_model(base, config)
    policy.train()
    optimizer = torch.optim.AdamW([p for p in policy.parameters() if p.requires_grad], lr=args.lr)
    updates = 0

    def likelihood(network, prefix, completion):
        tokens = torch.cat((prefix, completion), dim=1)
        logits = network(tokens, logits_to_keep=completion.size(1)+1).logits[:,:-1].float()
        return logits.log_softmax(-1).gather(-1, completion.unsqueeze(-1)).squeeze(-1)

    for _ in range(args.epochs):
        for row in rows:
            if not grpo:
                prompt = row["prompt"]
            else:
                dom = restore(page, row)
                prompt = policy_prompt(row, dom)
            template = tokenizer.apply_chat_template([{"role":"user","content":prompt}], tokenize=False,
                                                     add_generation_prompt=True, enable_thinking=False)
            prefix = tokenizer(template, add_special_tokens=False, return_tensors="pt").input_ids.to(device)
            optimizer.zero_grad()
            if not grpo:
                completion = tokenizer(json.dumps(row["answer"]) + tokenizer.eos_token,
                                       add_special_tokens=False, return_tensors="pt").input_ids.to(device)
                (-likelihood(policy, prefix, completion).mean()).backward()
            else:
                attempts, rewards = [], []
                for _ in range(8):
                    with torch.no_grad():
                        seq = policy.generate(prefix, do_sample=True, temperature=0.8, max_new_tokens=256)
                    completion = seq[:,prefix.size(1):]
                    attempts.append(completion)
                    rewards.append(score(page, row, tokenizer.decode(completion[0], skip_special_tokens=True)))
                scores = torch.tensor(rewards, device=device)
                advantages = (scores - scores.mean()) / (scores.std(unbiased=False) + 1e-6)
                for completion, advantage in zip(attempts, advantages):
                    policy.set_adapter("anchor")
                    with torch.no_grad():
                        anchor = likelihood(policy, prefix, completion)
                    policy.set_adapter("default")
                    current = likelihood(policy, prefix, completion)
                    delta = anchor - current
                    kl = delta.exp() - delta - 1
                    ratio = (current - current.detach()).exp()
                    ((-ratio * advantage + args.kl * kl).mean() / len(attempts)).backward()
            optimizer.step()
            updates += 1
            print(f"Update {updates}, peak CUDA allocation {torch.cuda.max_memory_allocated()/2**30:.2f} GiB", flush=True)
    policy.save_pretrained(args.output, selected_adapters=["default"])
    tokenizer.save_pretrained(args.output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["generate-warmup","generate-verifier","sft","grpo"])
    parser.add_argument("data", type=Path, help="JSONL examples or sandbox workflows")
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", default="Qwen/Qwen3-8B", help="Transformers base checkpoint for 4-bit QLoRA")
    parser.add_argument("--warmup-adapter", type=Path, help="Saved computer-use SFT adapter for GRPO")
    parser.add_argument("--max-steps", type=int, help="Limit optimizer updates for a hardware trial")
    parser.add_argument("--endpoint")
    parser.add_argument("--teacher")
    parser.add_argument("--lr",type=float, default=1e-6)
    parser.add_argument("--kl",type=float, default=0.04)
    parser.add_argument("--epochs",type=int, default=1)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.data.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows:
        parser.error("Training data is empty")
    if args.max_steps is not None:
        if args.max_steps < 1 or args.epochs != 1:
            parser.error("--max-steps needs a positive value and one epoch")
        rows = rows[:args.max_steps]
    if args.stage == "sft":
        train(args, rows, None)
        return
    if args.stage.startswith("generate") and not (args.endpoint and args.teacher):
        parser.error("Generation needs --endpoint and --teacher")
    if args.stage == "grpo" and not args.warmup_adapter:
        parser.error("Pass the warm-up adapter with --warmup-adapter")
    with sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            page = browser.new_page()
            if args.stage.startswith("generate"):
                prepare(args, rows, page)
            else:
                train(args, rows, page)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
