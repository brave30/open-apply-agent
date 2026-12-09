"""Build a small synthetic specialist pilot with candidate-disjoint test cases."""
import argparse
import json
from pathlib import Path

from auto_apply.applypilot import FORMS


def build(directory, profile):
    directory.mkdir(parents=True, exist_ok=False)
    rows = {"actions": [], "reviews": [], "test": []}
    for i, form in enumerate(list(FORMS) * 2):
        candidate = json.loads(profile.read_text(encoding="utf-8"))
        person = candidate["personal"]
        person.update(full_name=f"Candidate {i}", email=f"candidate{i}@example.test", city=f"Test City {i}")
        candidate["candidate_id"] = f"pilot-{i}"
        candidate["education"][0]["school"] = f"Test University {i}"
        role = candidate["work_experience"][0]
        role["description"] = f"Tested SQL reporting service {i}."
        state = {"profile":candidate, "job":"SQL test engineer", "selected_experiences":[role],
                 "selected_skills":["SQL"], "resume_bullets":[role["description"]],
                 "human_answers":{"availability":"Next month"}}
        labels = {"name":person["full_name"], "email":person["email"], "city":person["city"],
                  "school":candidate["education"][0]["school"], "experience":role["description"],
                  "skills":"SQL", "availability":"Next month","authorization":"Yes"}
        expected = {k:labels[k] for k in FORMS[form]}
        row = {"form":form,"blackboard":state,"expected":expected}
        if i >= len(FORMS):
            rows["test"].append(row)
            continue
        before = {}
        for k in expected:
            rows["actions"].append(dict(row,before=before.copy()))
            before[k] = expected[k]
        rows["actions"].append(dict(row,before=before.copy()))
        rows["reviews"].append(dict(row,before=before.copy()))
        key = "experience" if "experience" in before else "city"
        before[key] = "Led a professional engineering team for ten years." if key=="experience" else "Another City"
        rows["reviews"].append(dict(row,before=before))
    for name, records in rows.items():
        (directory/(name+".jsonl")).write_text("".join(json.dumps(r)+"\n" for r in records),encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.output, Path(__file__).resolve().parents[1]/"profiles/dummy.json")
