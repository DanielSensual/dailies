import json, os, sys, time, urllib.request, urllib.error
sys.path.insert(0, os.path.expanduser("~/Projects/dailies"))
from dailies import db, prompts
from dailies.meta import MetaClient
from dailies.governor import Governor
WORK = sys.argv[1]; KEY = os.environ["MODEL_API_KEY"]
conn = db.connect(WORK); gov = Governor(WORK, cap_usd=0.25); client = MetaClient()
def post(body):
    req = urllib.request.Request("https://api.meta.ai/v1/responses", data=json.dumps(body).encode(), headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, {"error": e.read().decode()[:500]}
def send(rid, fid, label, extra):
    items = [dict(x) for x in conn.execute("select * from reel_items where reel_id=? order by seq", (rid,))]
    dur = conn.execute("select duration from reels where id=?", (rid,)).fetchone()[0]
    inp = [{"type": "message", "role": "user", "content": [{"type": "input_file", "file_id": fid}, {"type": "input_text", "text": prompts.watch_prompt(items)}]}] + extra
    body = {"model": "muse-ember-1.0", "input": inp, "max_output_tokens": 4000, "reasoning": {"effort": prompts.EFFORT}, "store": False,
            "prompt_cache_key": "dailies-r%05d" % rid, "prompt_cache_retention": "24h",
            "text": {"format": {"type": "json_schema", "name": prompts.SCHEMA_NAME, "schema": prompts.SCHEMA, "strict": True}}}
    res = gov.reserve("probe", f"cache5:reel:{rid}:{label}", int(dur * 90) + 4500, 4000)
    st, js = post(body)
    if st != 200: gov.settle(res, None, status="failed", error=str(js)[:200]); print("  HTTP", st, js); return None
    u = js["usage"]; gov.settle(res, u, response_id=js.get("id"))
    text = "".join(c.get("text", "") for it in js.get("output", []) for c in (it.get("content") or []) if c.get("type") == "output_text")
    print(f"  {time.strftime('%H:%M:%S')} R{rid} {label:30s} in={u['input_tokens']} cached={u['input_tokens_details']['cached_tokens']} out={u['output_tokens']}")
    return text
def turn(role, text): return {"type": "message", "role": role, "content": [{"type": "output_text" if role == "assistant" else "input_text", "text": text}]}
SPEECH = 'Second job on the same reel. Leave "clips" as an empty list. Fill "hits" with every spoken line you can clearly hear, in order, one entry per sentence or complete thought: "n" is the clip number, "tc" the clock time when the line starts as MM:SS, "text" the words exactly as spoken, in the language spoken. Leave out filler sounds and anything you cannot make out. At most 60 lines.'
ASKQ = 'Another job on the same reel. Leave "clips" as an empty list. Fill "hits" with every moment that truly matches: {q}. Each hit has "n", "tc" as MM:SS and "text" in at most 16 words. If nothing matches, return an empty list.'
EMPTY = '{"clips": [], "hits": []}'
rid = 10
r = dict(conn.execute("select * from reels where id=?", (rid,)).fetchone())
fid = client.upload(r["path"]); print(f"reel {rid}: fresh upload, then watch, then continuation passes")
first = send(rid, fid, "1 watch (first read)", [])
send(rid, fid, "2 speech, continuation", [turn("assistant", EMPTY), turn("user", SPEECH)])
send(rid, fid, "3 ask, continuation", [turn("assistant", EMPTY), turn("user", ASKQ.format(q="someone laughing"))])
send(rid, fid, "4 ask with real pass-1 output", [turn("assistant", first), turn("user", ASKQ.format(q="a hand gesture"))])
print("re-upload of the same bytes (new file id), continuation:")
fid2 = client.upload(r["path"]); send(rid, fid2, "5 ask, new file id", [turn("assistant", EMPTY), turn("user", ASKQ.format(q="someone nodding"))])
print("spent in bake-off dir:", round(gov.spent(), 5)); gov.close()
