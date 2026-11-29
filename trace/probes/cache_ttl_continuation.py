"""How long does Ember keep a watched reel cached for continuation follow-ups?

Watches four fresh reels, then sends one continuation follow-up to each after 30, 60, 120
and 180 idle minutes. Each line it logs carries the token usage, so the spend can be
imported into the ledger with tools/import_external.py --usage-jsonl.

    python3 trace/probes/cache_ttl_continuation.py WORK OUT.jsonl 11,12,13,14
"""
import json, os, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from dailies import db, prompts
from dailies.meta import MetaClient

WORK, LOG = sys.argv[1], sys.argv[2]
REELS = [int(x) for x in sys.argv[3].split(",")]
IDLE_MINUTES = [30, 60, 120, 180]
conn = db.connect(WORK)
client = MetaClient()
KW = dict(effort=prompts.EFFORT, schema=prompts.SCHEMA, schema_name=prompts.SCHEMA_NAME)


def log(row: dict) -> None:
    with open(LOG, "a") as f:
        f.write(json.dumps(row) + "\n")


def usage_row(label: str, reel: int, reply: dict) -> dict:
    u = reply["usage"]
    return {"ts": time.strftime("%H:%M:%S"), "label": label, "reel": reel, "input_tokens": u["input_tokens"],
            "cached_tokens": u["input_tokens_details"]["cached_tokens"], "output_tokens": u["output_tokens"],
            "response_id": reply["id"]}


state = {}
for reel in REELS:
    row = conn.execute("SELECT path FROM reels WHERE id=?", (reel,)).fetchone()
    items = [dict(r) for r in conn.execute("SELECT * FROM reel_items WHERE reel_id=? ORDER BY seq", (reel,))]
    file_id = client.upload(row[0])
    first = [{"type": "input_file", "file_id": file_id}, {"type": "input_text", "text": prompts.watch_prompt(items)}]
    reply = client.respond(first, max_output_tokens=8000, cache_key="dailies-r%05d" % reel, **KW)
    log(usage_row("watch", reel, reply))
    state[reel] = (file_id, items, time.time())

for reel, minutes in zip(REELS, IDLE_MINUTES):
    file_id, items, t0 = state[reel]
    time.sleep(max(0, t0 + minutes * 60 - time.time()))
    body = {"model": "muse-ember-1.0", "input": prompts.followup_messages(file_id, items, prompts.ask_followup("someone laughing")),
            "max_output_tokens": 1500, "reasoning": {"effort": prompts.EFFORT}, "store": False,
            "prompt_cache_key": "dailies-r%05d" % reel, "prompt_cache_retention": "24h",
            "text": {"format": {"type": "json_schema", "name": prompts.SCHEMA_NAME, "schema": prompts.SCHEMA, "strict": True}}}
    req = urllib.request.Request("https://api.meta.ai/v1/responses", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + os.environ["MODEL_API_KEY"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        js = json.loads(r.read())
    row = usage_row("followup", reel, {"usage": js["usage"], "id": js.get("id")})
    row.update({"idle_minutes": minutes, "survived": row["cached_tokens"] > 0})
    log(row)
