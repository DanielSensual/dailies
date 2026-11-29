import json, os, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.expanduser("~/Projects/dailies"))
from dailies import db, prompts
from dailies.governor import Governor
WORK = sys.argv[1]; KEY = os.environ["MODEL_API_KEY"]
conn = db.connect(WORK); gov = Governor(WORK, cap_usd=0.25)
def post(body):
    req = urllib.request.Request("https://api.meta.ai/v1/responses", data=json.dumps(body).encode(), headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, {"error": e.read().decode()[:500]}
def followup(rid, label, question, assistant_text='{"clips": [], "hits": []}'):
    fid = conn.execute("select file_id from uploads where reel_id=?", (rid,)).fetchone()
    if not fid: print("no upload row for", rid); return
    items = [dict(x) for x in conn.execute("select * from reel_items where reel_id=? order by seq", (rid,))]
    dur = conn.execute("select duration from reels where id=?", (rid,)).fetchone()[0]
    inp = [{"type": "message", "role": "user", "content": [{"type": "input_file", "file_id": fid[0]}, {"type": "input_text", "text": prompts.watch_prompt(items)}]},
           {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": assistant_text}]},
           {"type": "message", "role": "user", "content": [{"type": "input_text", "text": question}]}]
    body = {"model": "muse-ember-1.0", "input": inp, "max_output_tokens": 1500, "reasoning": {"effort": prompts.EFFORT}, "store": False,
            "prompt_cache_key": "dailies-r%05d" % rid, "prompt_cache_retention": "24h",
            "text": {"format": {"type": "json_schema", "name": prompts.SCHEMA_NAME, "schema": prompts.SCHEMA, "strict": True}}}
    res = gov.reserve("probe", f"cache4:reel:{rid}:{label}", int(dur * 90) + 3500, 1500)
    st, js = post(body)
    if st != 200: gov.settle(res, None, status="failed", error=str(js)[:200]); print("  HTTP", st, js); return
    u = js["usage"]; gov.settle(res, u, response_id=js.get("id"))
    text = "".join(c.get("text", "") for it in js.get("output", []) for c in (it.get("content") or []) if c.get("type") == "output_text")
    print(f"  {time.strftime('%H:%M:%S')} R{rid} {label:26s} in={u['input_tokens']} cached={u['input_tokens_details']['cached_tokens']} out={u['output_tokens']} | {text[:150]}")
Q = 'Now a different job. Leave "clips" as an empty list. Fill "hits" with every moment that matches: {q}. Each hit has "n" (the clip number), "tc" (the clock time as MM:SS read from the picture) and "text" (at most 16 words). If nothing matches, return an empty list.'
print("reel 9 (watched 1 min ago, twice):"); followup(9, "followup 1", Q.format(q="someone laughing")); followup(9, "followup 2", Q.format(q="a hand gesture"))
print("reel 7 (watched once ~2 min ago):"); followup(7, "followup 1", Q.format(q="someone laughing"))
print("reel 6 (watched once at 14:36):"); followup(6, "followup 1", Q.format(q="someone laughing")); followup(6, "followup 2", Q.format(q="a hand gesture"))
print("spent in bake-off dir:", round(gov.spent(), 5)); gov.close()
