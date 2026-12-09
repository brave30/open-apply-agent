import builtins,json,sys,os,sqlite3
from pathlib import Path
from auto_apply import applypilot as p
os.environ["APPLYPILOT_BROWSER_CHANNEL"]="chrome"
out=Path("artifacts/q8-live")
answers=dict(zip(("name","email","experience","skills","city","school","authorization","availability"),("Alex Example","alex@example.test","Built synthetic test services.","Python, SQL, Playwright","Example City","Example University","Yes","Next month")))
def reply(question):
    key=next(k for k,(label,_) in p.FIELDS.items() if label==question.strip())
    print("Synthetic human prompt:",key,flush=True)
    return answers[key]
builtins.input=reply
for form in p.FORMS:
    dest=out/(form+".json")
    if dest.exists(): continue
    print("Starting",form,flush=True)
    sys.argv=["applypilot","--profile","profiles/dummy.json","--job",str(out/"job.txt"),"--endpoint","http://127.0.0.1:11434/v1","--form",form,"--result",str(dest),"--memory",str(out/"memory.db")]
    for role in ("resume","computer","verifier"):sys.argv.extend(["--"+role+"-model","qwen3:8b-q8_0"])
    p.main()
    result=json.loads(dest.read_text())
    print(form,result["submitted"],[(f["field"],f["value"]) for f in result["final"]],flush=True)
