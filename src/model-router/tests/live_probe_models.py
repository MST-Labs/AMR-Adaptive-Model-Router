import os, subprocess, json, sys, time
model = sys.argv[1]
env = {k:v for k,v in os.environ.items() if not (k.startswith("CLAUDE_CODE_") or k=="CLAUDECODE" or k.startswith("ANTHROPIC_"))}
env["AMR_INTERNAL"]="1"
t=time.time()
p = subprocess.run(["claude","-p","Reply with the single word OK.","--model",model,"--output-format","stream-json","--verbose","--max-turns","1","--max-budget-usd","0.5"],
    stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, cwd=sys.argv[2], timeout=180, encoding="utf-8")
dt=time.time()-t
out={"model_arg":model,"rc":p.returncode,"latency_s":round(dt,2),"stderr":p.stderr[-400:]}
for line in p.stdout.splitlines():
    try: e=json.loads(line)
    except: continue
    if e.get("type")=="system" and e.get("subtype")=="init":
        out["init"]={k:e.get(k) for k in ("model","apiKeySource","claude_code_version","permissionMode","output_style")}
    if e.get("type")=="result":
        out["result"]={k:e.get(k) for k in ("subtype","is_error","result","total_cost_usd","num_turns")}
        out["modelUsage_keys"]=list((e.get("modelUsage") or {}).keys())
print(json.dumps(out))
