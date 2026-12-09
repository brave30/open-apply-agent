import json
import sqlite3

from playwright.sync_api import sync_playwright

from auto_apply.applypilot import launch_browser, FORMS, human_answer
from auto_apply.pilot_training import restore, score


def test_candidate_memory_is_scoped_and_asked_once(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE answers(candidate,field,answer,PRIMARY KEY(candidate,field))")
    inputs = iter(["Immediately", "Next month"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    assert human_answer(db, "a", "availability", []) == "Immediately"
    assert human_answer(db, "a", "availability", []) == "Immediately"
    assert human_answer(db, "b", "availability", []) == "Next month"
    db.close()


def test_browser_rewards_use_isolated_attempts():
    workflow = {"form":"general","expected":dict.fromkeys(FORMS["general"], "example")}
    with sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            page = browser.new_page()
            for name, keys in FORMS.items():
                assert [f["field"] for f in restore(page, {"form":name})] == list(keys)
            fill = json.dumps({"tool":"fill","field":"name","value":"example"})
            assert score(page,workflow,fill) == 0.95
            assert score(page,workflow,fill) == 0.95
            assert score(page,workflow,"bad json") == -0.25
            assert score(page,workflow,'{"tool":"submit"}') == -0.25
            workflow["before"] = dict(workflow["expected"], name="Wrong person")
            assert score(page,workflow,'{"tool":"submit"}') == -1.05
            workflow["before"] = workflow["expected"]
            assert score(page,workflow,fill) == -0.25
            assert score(page,workflow,'{"tool":"submit"}') == 1.95
        finally:
            browser.close()

def test_role_handoffs_and_verified_submission_across_forms(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    from auto_apply import applypilot as pilot

    answers = {"name":"Alex Example", "email":"alex@example.test", "experience":"Built synthetic test services.",
               "skills":"Python", "city":"Example City", "school":"Example University",
               "authorization":"Yes", "availability":"Next month"}
    calls = []
    def respond(endpoint, model, prompt):
        data = json.loads(prompt.split("Return only JSON.\n")[1])
        if model == "resume":
            return {"skills":["Python"], "experiences":[0], "bullets":["Built Python test services."]}
        state = data["blackboard"]
        assert state["selected_skills"] == ["Python"]
        assert state["resume_bullets"] == ["Built Python test services."]
        if model == "computer":
            key = data["remaining"][0]
            value = answers[key]
            if key == "city":
                value = "Wrong city"
            return {"field":key, "tool":"select" if key == "authorization" else "fill",
                    "value":value, "confidence":0.5 if key == "availability" else 1}
        assert model == "verifier"
        return {"entries":{f["field"]:{"value":answers[f["field"]],"reason":"Checked fixture"}
                           for f in state["draft"]}}
    def ask(question):
        calls.append(question)
        return "Next month"
    monkeypatch.setattr(pilot, "chat", respond)
    monkeypatch.setattr("builtins.input", ask)
    job = tmp_path / "job.txt"
    job.write_text("Python developer", encoding="utf-8")
    args = SimpleNamespace(profile=Path(__file__).resolve().parents[1]/"profiles/dummy.json",
                           job=job, baseline=False, endpoint="test", resume_model="resume",
                           computer_model="computer", verifier_model="verifier")
    with sqlite3.connect(tmp_path/"answers.sqlite") as db, sync_playwright() as pw:
        db.execute("CREATE TABLE answers(candidate,field,answer,PRIMARY KEY(candidate,field))")
        browser = launch_browser(pw)
        try:
            page = browser.new_page()
            for form, keys in FORMS.items():
                args.form = form
                result = pilot.run(args,page,db)
                assert result["submitted"]
                assert {f["field"]:f["value"] for f in result["final"]} == {k:answers[k] for k in keys}
                if form == "location":
                    assert any(f["value"] == "Wrong city" for f in result["blackboard"]["draft"])
        finally:
            browser.close()
    assert len(calls) == 1

def test_completed_training_state_requests_submission():
    from auto_apply.pilot_training import policy_prompt
    row = {"expected":{"name":"Alex"}, "blackboard":{}}
    assert '{"tool":"submit"}' in policy_prompt(row, [{"field":"name","value":"Alex"}])
    assert "Choose one remaining field" in policy_prompt(row, [{"field":"name","value":""}])

    # Hidden benchmark labels must never change the policy observation.
    dom = [{"field":"name","value":"Alex"}]
    assert policy_prompt(row, dom) == policy_prompt(dict(row, expected={"name":"Another"}), dom)
