import json, os, sys, time
sys.path.insert(0, os.path.expanduser("~/Projects/dailies"))
from dailies import db, prompts
from dailies.meta import MetaClient
WORK = sys.argv[1]
conn = db.connect(WORK); client = MetaClient()
LOG = sys.argv[2]
def call(reel, q):
    fid = conn.execute("select file_id from uploads where reel_id=?", (reel,)).fetchone()[0]
    items = [dict(r) for r in conn.execute("select * from reel_items where reel_id=? order by seq", (reel,))]
    r = client.respond([{"type": "input_file", "file_id": fid}, {"type": "input_text", "text": prompts.ask_prompt(items, q)}],
                       max_output_tokens=1500, effort=prompts.EFFORT, schema=prompts.SCHEMA, schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel)
    u = r["usage"]; c = u["input_tokens_details"]["cached_tokens"]
    line = {"ts": time.strftime("%H:%M:%S"), "reel": reel, "q": q, "input_tokens": u["input_tokens"], "cached_tokens": c, "output_tokens": u["output_tokens"], "response_id": r["id"]}
    open(LOG, "a").write(json.dumps(line) + "\n"); return c
t0 = time.time()
for reel in (3, 4, 5, 6):
    call(reel, "someone smiling")          # warm each reel now
plan = [(4 * 60, 3), (9 * 60, 4), (18 * 60, 5), (35 * 60, 6)]   # idle seconds -> reel
for idle, reel in plan:
    time.sleep(max(0, t0 + idle - time.time()))
    c = call(reel, "a hand gesture")
    open(LOG, "a").write(json.dumps({"idle_minutes": idle / 60, "reel": reel, "survived": c > 0}) + "\n")
