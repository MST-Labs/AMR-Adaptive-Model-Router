import os, subprocess, json, sys, time
prompt, model, cwd = sys.argv[1], sys.argv[2], sys.argv[3]
env = {k:v for k,v in os.environ.items() if not (k.startswith("CLAUDE_CODE_") or k=="CLAUDECODE" or k.startswith("ANTHROPIC_") or k.startswith("AMR_"))}
cmd=["claude","-p",prompt,"--model",model,"--output-format","stream-json","--verbose","--max-budget-usd","5"]
if len(sys.argv)>4: cmd += sys.argv[4:]
t=time.time()
p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, cwd=cwd, timeout=600, encoding="utf-8")
out={"rc":p.returncode,"latency_s":round(time.time()-t,1)}
for line in p.stdout.splitlines():
    try: e=json.loads(line)
    except: continue
    if e.get("type")=="system" and e.get("subtype")=="init": out["init_model"]=e.get("model")
    if e.get("type")=="result": out["is_error"]=e.get("is_error")
print(json.dumps(out,indent=1))
