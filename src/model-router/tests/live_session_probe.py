import os, subprocess, json, sys, time
prompt, model, cwd = sys.argv[1], sys.argv[2], sys.argv[3]
env = {k:v for k,v in os.environ.items() if not (k.startswith("CLAUDE_CODE_") or k=="CLAUDECODE" or k.startswith("ANTHROPIC_") or k.startswith("AMR_"))}
cmd=["claude","-p",prompt,"--model",model,"--output-format","stream-json","--verbose","--max-budget-usd","5"]
if len(sys.argv)>4: cmd += sys.argv[4:]
t=time.time()
p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, cwd=cwd, timeout=600, encoding="utf-8")
out={"rc":p.returncode,"latency_s":round(time.time()-t,1)}
hooks=[]
for line in p.stdout.splitlines():
    try: e=json.loads(line)
    except: continue
    if e.get("type")=="system" and e.get("subtype")=="init": out["init_model"]=e.get("model"); out["apiKeySource"]=e.get("apiKeySource"); out["agents_has_workers"]=[a for a in (e.get("agents") or []) if "worker" in str(a)]
    if e.get("type")=="system" and "hook" in str(e.get("subtype","")): hooks.append({k:str(e.get(k))[:300] for k in ("subtype","hook_name","hook_event","output","stdout")})
    if e.get("type")=="assistant":
        for c in e["message"].get("content",[]):
            if c.get("type")=="tool_use": out.setdefault("tool_uses",[]).append({"name":c["name"],"input":{k:str(v)[:80] for k,v in c["input"].items()}})
    if e.get("type")=="result": out["result"]=str(e.get("result"))[:700]; out["is_error"]=e.get("is_error"); out["modelUsage"]={k:{"in":v.get("inputTokens"),"out":v.get("outputTokens")} for k,v in (e.get("modelUsage") or {}).items()}
out["hook_events"]=hooks
print(json.dumps(out,indent=1))
