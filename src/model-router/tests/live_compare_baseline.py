import sys, os, json, re, subprocess, time
sys.path.insert(0, os.path.expanduser("~/.claude/model-router"))
import router
cfg, reg = router.load_config(), router.load_registry()
cwd = os.path.abspath("unrelated")
def chk_t1(t): return ("goedemorgen" in t.lower()) and ("tien" in t.lower())
def chk_t2(t):
    lines=[l.strip() for l in t.strip().strip("`").replace("csv\n","").splitlines() if l.strip()]
    return lines[-3:]==["name,age","Anna,31","Ben,45"]
def chk_t3(t):
    m=re.search(r"```(?:python)?\n(.*?)```", t, re.S); code=m.group(1) if m else t
    ns={}
    try:
        exec(code, ns); f=ns["is_prime"]
        return all(f(n)==e for n,e in [(0,False),(1,False),(2,True),(3,True),(4,False),(17,True),(18,False),(7919,True),(-5,False)])
    except Exception as e: return False
tasks=[("T1 translation","Translate into Dutch and output only the translation: 'Good morning, the meeting starts at ten.'",chk_t1),
       ("T2 extraction","Convert to CSV with header name,age and output only the CSV, no code fence: Anna is 31, Ben is 45.",chk_t2),
       ("T3 coding","Write a Python function is_prime(n) that returns a bool and handles n < 2. Output only one python code block, no explanation.",chk_t3)]
rows=[]
con=router.db()
for name,prompt,chk in tasks:
    c=router.classify(prompt); sel=router.select_model(c,reg,cfg)
    for arm,model in (("baseline (your default: sonnet)","sonnet"),("AMR",sel["selected"])):
        r=router.run_once(prompt, model, cwd, cfg)
        res=router.classify_result(r); ok=res=="success" and chk(r.get("text") or "")
        actual=router.actual_model_from(r, reg["models"][model]["resolved_id"])
        mu=(r.get("model_usage") or {}).get(actual or "",{})
        if arm=="AMR":
            router.log_route(con, task_id=router.new_task_id("cmp",prompt), c=c, sel=sel, mode="launcher_run",
                evidence_type="verified_launcher" if actual else "launcher_flag", prompt=prompt, actual_model=actual,
                latency_ms=r["latency_ms"], usage={"input_tokens":mu.get("inputTokens"),"output_tokens":mu.get("outputTokens"),"notional_cost_usd":r.get("notional_cost_usd")},
                outcome="success" if ok else "failure", verification={"check":name,"passed":ok})
        rows.append({"task":name,"arm":arm,"score":c["score"],"model":model,"actual_model":actual,"check_passed":ok,"latency_s":round(r["latency_ms"]/1000,2),
                     "worker_out_tokens":mu.get("outputTokens"),"apiKeySource":r.get("api_key_source")})
print(json.dumps(rows,indent=1))
json.dump(rows,open("compare_results.json","w"),indent=1)
