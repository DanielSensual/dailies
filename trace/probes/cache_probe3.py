import json, os, sys, time
sys.path.insert(0, os.path.expanduser("~/Projects/dailies"))
from dailies import db, prompts
from dailies.meta import MetaClient
from dailies.governor import Governor
WORK = sys.argv[1]
conn = db.connect(WORK); gov = Governor(WORK, cap_usd=0.25); client = MetaClient()
def reel(rid):
    r = dict(conn.execute("select * from reels where id=?", (rid,)).fetchone())
    items = [dict(x) for x in conn.execute("select * from reel_items where reel_id=? order by seq", (rid,))]
    return r, items
def call(rid, fid, items, dur, label, text, max_out=1500):
    res = gov.reserve("probe", f"cache3:reel:{rid}:{label}", int(dur * 90) + 3000, max_out)
    r = client.respond([{"type": "input_file", "file_id": fid}, {"type": "input_text", "text": text}], max_output_tokens=max_out, effort=prompts.EFFORT, schema=prompts.SCHEMA, schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % rid)
    gov.settle(res, r["usage"], response_id=r["id"], latency=r["latency"]); u = r["usage"]
    print(f"  {time.strftime('%H:%M:%S')} R{rid} {label:22s} in={u['input_tokens']} cached={u['input_tokens_details']['cached_tokens']} out={u['output_tokens']} {r['latency']:.1f}s")
# A: fresh upload, first call = WATCH prompt, then two ASK prompts
r, items = reel(7); fid = client.upload(r["path"]); print("A  reel 7: upload -> watch -> ask -> ask")
call(7, fid, items, r["duration"], "1 watch", prompts.watch_prompt(items), 8000)
call(7, fid, items, r["duration"], "2 ask", prompts.ask_prompt(items, "someone laughing"))
call(7, fid, items, r["duration"], "3 ask", prompts.ask_prompt(items, "a hand gesture"))
# B: fresh upload, first call = ASK prompt, then ASK
r, items = reel(8); fid = client.upload(r["path"]); print("B  reel 8: upload -> ask -> ask")
call(8, fid, items, r["duration"], "1 ask", prompts.ask_prompt(items, "someone laughing"))
call(8, fid, items, r["duration"], "2 ask", prompts.ask_prompt(items, "a hand gesture"))
# C: fresh upload, WATCH twice (same prompt), then ask
r, items = reel(9); fid = client.upload(r["path"]); print("C  reel 9: upload -> watch -> watch -> ask")
call(9, fid, items, r["duration"], "1 watch", prompts.watch_prompt(items), 8000)
call(9, fid, items, r["duration"], "2 watch again", prompts.watch_prompt(items), 8000)
call(9, fid, items, r["duration"], "3 ask", prompts.ask_prompt(items, "someone laughing"))
print("spent in bake-off dir:", round(gov.spent(), 5)); gov.close()
