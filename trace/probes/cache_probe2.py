import json, os, sys, time
sys.path.insert(0, os.path.expanduser("~/Projects/dailies"))
from dailies import db, prompts
from dailies.meta import MetaClient
from dailies.governor import Governor
WORK = sys.argv[1]; REEL = int(sys.argv[2]); variants = sys.argv[3].split(",")
conn = db.connect(WORK); gov = Governor(WORK, cap_usd=0.25); client = MetaClient()
fid = conn.execute("select file_id from uploads where reel_id=?", (REEL,)).fetchone()[0]
items = [dict(r) for r in conn.execute("select * from reel_items where reel_id=? order by seq", (REEL,))]
dur = conn.execute("select duration from reels where id=?", (REEL,)).fetchone()[0]
QS = ["someone laughing", "a phone being used", "hands clasped together", "the camera moving", "someone nodding", "a hat or cap visible"]
for i, v in enumerate(variants):
    max_out = int(v)
    rid = gov.reserve("probe", f"cache2:reel:{REEL}:{v}:{i}", int(dur * 90) + 3000, max_out)
    r = client.respond([{"type": "input_file", "file_id": fid}, {"type": "input_text", "text": prompts.ask_prompt(items, QS[i % len(QS)])}],
                       max_output_tokens=max_out, effort=prompts.EFFORT, schema=prompts.SCHEMA, schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % REEL)
    c = gov.settle(rid, r["usage"], response_id=r["id"], latency=r["latency"]); u = r["usage"]
    print(f"{time.strftime('%H:%M:%S')} max_out={max_out:5d} q={QS[i % len(QS)]!r:28s} in={u['input_tokens']} cached={u['input_tokens_details']['cached_tokens']} out={u['output_tokens']} ${c:.5f} hits={len((r['json'] or {}).get('hits', []))}")
gov.close()
