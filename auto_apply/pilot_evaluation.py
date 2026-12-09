"""Score saved sandbox runs against independently labeled benchmark cases."""
import argparse
import json
from pathlib import Path
from .applypilot import chat, instruction


def evaluate(cases, endpoint, judge):
    rows = []
    seen = {}
    for case, result in cases:
        state = result["blackboard"]
        expected = case["expected"]
        draft = {f["field"]:f["value"] for f in state["draft"]}
        final = {f["field"]:f["value"] for f in result["final"]}
        if set(draft) != set(expected) or set(final) != set(expected):
            raise ValueError("Expected labels must cover every form field")
        scores = chat(endpoint, judge, instruction(
            'Rate resume versus form consistency and verifier factual error detection on a 1 to 5 scale. '
            'Compare draft errors, corrections and expected labels. Return JSON with numeric keys '
            'consistency and detection and a rationale.', state, expected=expected, final=final, review=result["review"]))
        if any(not 1 <= scores[k] <= 5 for k in ("consistency","detection")):
            raise ValueError("Judge returned a score outside the rubric")
        errors = {key for key in expected if expected[key] != draft[key]}
        person = state["profile"]["candidate_id"]
        previous = seen.setdefault(person, set())
        repeats = previous.intersection(expected)
        rows.append({"form":result["form"], "judge":scores, "fields":len(expected),
                     "draft_correct":len(expected)-len(errors),
                     "final_correct":sum(final[k] == v for k,v in expected.items()),
                     "repeat_opportunities":len(repeats),"recurring_errors":len(repeats & errors),
                     "submitted":result["submitted"]})
        previous.update(errors)
    count = sum(r["fields"] for r in rows)
    opportunities = sum(r["repeat_opportunities"] for r in rows)
    return {"applications":rows, "field_accuracy":sum(r["draft_correct"] for r in rows)/count,
            "consistency":sum(r["judge"]["consistency"] for r in rows)/len(rows),
            "error_detection":sum(r["judge"]["detection"] for r in rows)/len(rows),
            "recurring_error_rate":sum(r["recurring_errors"] for r in rows)/opportunities if opportunities else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="Ordered JSONL cases with result path and expected field values")
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--judge", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    cases = []
    for line in args.manifest.read_text(encoding="utf-8").splitlines():
        if line.strip():
            case = json.loads(line)
            result = json.loads((args.manifest.parent / case["result"]).read_text(encoding="utf-8"))
            cases.append((case,result))
    if not cases:
        parser.error("An evaluation requires at least one result")
    args.output.write_text(json.dumps(evaluate(cases,args.endpoint,args.judge), indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
