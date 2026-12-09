"""ApplyPilot's three-agent pipeline and in-process ATS browser sandbox."""
import argparse
import json
import os
import sqlite3
import urllib.request
from contextlib import closing
from html import escape
from pathlib import Path

from playwright.sync_api import sync_playwright

from .profile import Profile


# Stable question keys let different layouts reuse the same human answer.
FIELDS = {
    "name": ("Full name", "input"),
    "email": ("Email address", "input"),
    "experience": ("Relevant experience", "textarea"),
    "skills": ("Relevant skills", "textarea"),
    "city": ("Current city", "input"),
    "school": ("School", "input"),
    "authorization": ("Are you authorized to work in the United States?", "select"),
    "availability": ("When can you start?", "input"),
}
FORMS = {
    "general": ("name", "email", "experience", "skills"),
    "technical": ("email", "skills", "experience", "availability"),
    "graduate": ("name", "school", "skills", "experience"),
    "location": ("name", "city", "authorization", "email"),
    "screening": ("authorization", "availability", "skills", "experience"),
}


def launch_browser(pw):
    return pw.chromium.launch(channel=os.getenv("APPLYPILOT_BROWSER_CHANNEL"))


def render_form(keys):
    controls = []
    for key in keys:
        question, tag = FIELDS[key]
        attrs = f'id="{key}" required'
        if tag == "select":
            control = f'<select {attrs}><option></option><option>Yes</option><option>No</option></select>'
        elif tag == "textarea":
            control = f'<textarea {attrs}></textarea>'
        else:
            control = f'<input {attrs}>'
        controls.append(f'<label for="{key}">{escape(question)}</label>{control}')
    return '<form onsubmit="event.preventDefault();this.dataset.submitted=1">' + ''.join(controls) + '<button>Submit</button></form>'


def snapshot(page):
    return page.locator("input,textarea,select").evaluate_all(
        "(nodes) => nodes.map(n => ({field:n.id, question:n.labels[0].textContent,"
        "tag:n.localName,value:n.value,options:Array.from(n.options||[],o=>o.value)}))"
    )


def chat(endpoint, model, prompt):
    body = {"model": model, "temperature": 0, "max_tokens": 3000,
            "messages": [{"role": "user", "content": prompt}]}
    if model.lower().startswith("qwen3:") and endpoint.rstrip("/").endswith("/v1"):
        return ollama_chat(endpoint, model, prompt)
    req = urllib.request.Request(endpoint.rstrip("/") + "/chat/completions",
        json.dumps(body).encode(), headers={"Content-Type": "application/json",
        "Authorization": "Bearer " + os.getenv("MODEL_API_KEY", "")})
    with urllib.request.urlopen(req, timeout=180) as response:
        content = json.load(response)["choices"][0]["message"]["content"]
    return json.loads(content.split("</think>")[-1].strip().removeprefix("```json").removesuffix("```").strip())


def ollama_chat(endpoint, model, prompt):
    """Use Ollama structured decoding for the three sandbox role responses."""
    task, _, payload = prompt.partition("\nReturn only JSON.\n")
    data = json.loads(payload) if payload else {}
    def record(properties):
        return {"type": "object", "properties": properties, "required": list(properties),
                "additionalProperties": False}

    schema = "json"
    if task == RESUME:
        schema = record({"experiences": {"type": "array", "items": {"type": "integer"}},
                         "skills": {"type": "array", "items": {"type": "string"}},
                         "bullets": {"type": "array", "items": {"type": "string"}}})
    elif task == POLICY and data.get("remaining"):
        schema = record({"field": {"type":"string", "enum": data["remaining"]},
                         "tool":{"type":"string","enum":["select","fill"]},
                         "value":{"type":["string","null"]},
                         "confidence":{"type":"number","minimum":0,"maximum":1}})
    elif task == VERIFY:
        entry = record({"value":{"type":["string","null"]}, "reason":{"type":"string"}})
        schema = record({"entries":record({f["field"]:entry for f in data["blackboard"]["draft"]})})
    body = {"model":model, "stream":False, "think":False, "format":schema,
            "messages":[{"role":"user","content":prompt}], "options":{"temperature":0}}
    request = urllib.request.Request(endpoint.rstrip("/")[:-3] + "/api/chat", json.dumps(body).encode(),
                                     headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(request, timeout=180) as response:
        return json.loads(json.load(response)["message"]["content"])


def human_answer(db, candidate, key, options):
    row = db.execute("SELECT answer FROM answers WHERE candidate=? AND field=?", (candidate, key)).fetchone()
    if row:
        return row[0]
    while True:
        value = input(FIELDS[key][0] + " ").strip()
        if value and (not options or value in options):
            break
        print("Enter a value" + (f" from {options}" if options else "") + ".")
    with db:
        db.execute("INSERT OR IGNORE INTO answers VALUES (?,?,?)", (candidate, key, value))
    return db.execute("SELECT answer FROM answers WHERE candidate=? AND field=?", (candidate, key)).fetchone()[0]


def apply_action(page, action, allowed):
    key = action["field"]
    if key not in allowed:
        raise ValueError("Action targets a field outside this step")
    control = page.locator("#" + key)
    if action["tool"] == "select" and FIELDS[key][1] == "select":
        control.select_option(label=action["value"], timeout=1500)
    elif action["tool"] == "fill" and FIELDS[key][1] != "select":
        control.fill(action["value"], timeout=1500)
    else:
        raise ValueError("Tool incompatible with control")


def instruction(role, state, **data):
    return role + "\nReturn only JSON.\n" + json.dumps({"blackboard": state, **data})


RESUME = ('Select relevant work experience indices and skills from the profile, ordered by relevance to the job. '
          'Rewrite each selected experience as one resume bullet aligned with the job, in the same order, '
          'using only facts from that experience and the selected skills. Return '
          '{"experiences":[0],"skills":["skill"],"bullets":["tailored bullet"]}.')
POLICY = ('Choose one remaining field and return {"field":"id","tool":"fill or select",'
          '"value":"grounded answer","confidence":0.0}. Set confidence from 0 to 1 based on evidence. Use high confidence for exact profile facts. Use null for unknown answers. Choose select for a select tag and fill otherwise.')
VERIFY = ('Review every entry against source facts, human answers and selected resume evidence. '
          'Check overlapping dates and academic versus professional experience. Return '
          '{"entries":{"field id":{"value":"correct factual answer or null","reason":"explanation"}}}.')


def run(args, page, db):
    profile = Profile.load(args.profile)
    source = profile.model_dump(exclude={"resume_files", "verified_answers"})
    source["verified_answers"] = [a.model_dump() for a in profile.verified_answers if a.verified and a.verified_at]
    state = {"profile": source, "job": args.job.read_text(encoding="utf-8")}
    selected = chat(args.endpoint, args.resume_model, instruction(RESUME, state))
    indices, skills, bullets = selected["experiences"], selected["skills"], selected["bullets"]
    if not isinstance(indices, list) or any(type(i) != int or not 0 <= i < len(profile.work_experience) for i in indices):
        raise ValueError("Resume agent selected an invalid experience")
    if not isinstance(skills, list) or any(s not in profile.skills for s in skills):
        raise ValueError("Resume agent selected an unknown skill")
    if len(indices) != len(set(indices)):
        raise ValueError("Resume agent selected an experience twice")
    if not isinstance(bullets, list) or len(bullets) != len(indices) or any(
            not isinstance(b, str) or not b.strip() for b in bullets):
        raise ValueError("Resume agent must write one bullet per selected experience")
    state["selected_experiences"] = [profile.work_experience[i].model_dump() for i in indices]
    state["selected_skills"] = list(dict.fromkeys(skills))
    state["resume_bullets"] = [b.strip() for b in bullets]
    baseline = args.baseline
    keys = FORMS[args.form]
    state["human_answers"] = {k:v for k,v in db.execute(
        "SELECT field,answer FROM answers WHERE candidate=?", (profile.candidate_id,)) if k in keys and not baseline}
    page.set_content(render_form(keys))
    remaining = list(keys)
    while remaining:
        dom = snapshot(page)
        action = chat(args.endpoint, args.computer_model, instruction(POLICY, {"profile":source,"job":state["job"]} if baseline else state, dom=dom, remaining=remaining))
        key = action["field"]
        if key not in remaining:
            raise ValueError("Computer agent did not select a remaining field")
        options = next(f["options"] for f in dom if f["field"] == key)
        if baseline and action["value"] is None:
            action["value"] = ""
        if not baseline and (key in state["human_answers"] or not action["value"] or not 0.7 <= float(action["confidence"]) <= 1):
            action["value"] = human_answer(db, profile.candidate_id, key, options)
            state["human_answers"][key] = action["value"]
        apply_action(page, action, remaining)
        remaining.remove(key)
    state["draft"] = snapshot(page)
    entries = chat(args.endpoint, args.verifier_model, instruction(VERIFY, {"profile":source,"job":state["job"],"draft":state["draft"]} if baseline else state))["entries"]
    if set(entries) != set(keys):
        raise ValueError("Verifier must review every field")
    flags = [f["field"] for f in state["draft"] if entries[f["field"]]["value"] != f["value"]]
    for field in state["draft"]:
        key = field["field"]
        value = state["human_answers"].get(key) or entries[key]["value"]
        if not value and baseline:
            continue
        if not value:
            value = human_answer(db, profile.candidate_id, key, field["options"])
            state["human_answers"][key] = value
        if value != field["value"]:
            apply_action(page, {"field":key, "tool":"select" if field["tag"] == "select" else "fill",
                                "value":value}, keys)
        if page.locator("#" + key).input_value() != value:
            raise ValueError("Verified value did not reach the DOM")
    page.get_by_role("button", name="Submit").click()
    return {"mode":"baseline" if baseline else "specialized", "form":args.form, "blackboard":state, "review":entries, "flags":flags, "final":snapshot(page),
            "submitted":page.locator("form").get_attribute("data-submitted") == "1"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("profile","job","result"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--memory", type=Path, default=Path("applypilot.sqlite3"))
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--resume-model", default="Qwen/Qwen3-8B")
    parser.add_argument("--baseline", action="store_true", help="Use prompted base model for all roles without shared selections or persistent answers")
    parser.add_argument("--computer-model", help="GRPO-trained checkpoint")
    parser.add_argument("--verifier-model", help="Verifier SFT checkpoint")
    parser.add_argument("--form", choices=FORMS, default="general")
    args = parser.parse_args()
    if args.baseline:
        args.computer_model = args.verifier_model = args.resume_model
    elif not args.computer_model or not args.verifier_model:
        parser.error("The specialized pipeline requires --computer-model and --verifier-model")
    with closing(sqlite3.connect(":memory:" if args.baseline else args.memory)) as db, sync_playwright() as pw:
        db.execute("CREATE TABLE IF NOT EXISTS answers(candidate TEXT,field TEXT,answer TEXT NOT NULL,PRIMARY KEY(candidate,field))")
        browser = launch_browser(pw)
        try:
            result = run(args, browser.new_page(), db)
            args.result.write_text(json.dumps(result, indent=2), encoding="utf-8")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
