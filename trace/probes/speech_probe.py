import json, os, sys, time
sys.path.insert(0, os.path.expanduser("~/Projects/dailies"))
from dailies import db, prompts
from dailies.meta import MetaClient
from dailies.governor import Governor
WORK = sys.argv[1]; REELS = [int(x) for x in sys.argv[2].split(",")]
SPEECH = """You are transcribing footage for a film editor. This video is a watch reel: {count} clip(s) played back to back. A clock is burned into the top-left corner as R<reel number> MM:SS. The clips sit at these clock times:

{lines}

Listen to the whole reel. Leave "clips" as an empty list. Fill "hits" with every spoken line you can clearly hear, in order, one entry per sentence or complete thought. Each has "n", the clip number above; "tc", the clock time when the line starts as MM:SS, read from the picture and inside that clip's range; and "text", the words exactly as spoken, in the language spoken. Leave out filler sounds and anything you cannot make out. Do not describe the picture. At most 60 lines."""
conn = db.connect(WORK); gov = Governor(WORK, cap_usd=0.25); client = MetaClient()
for reel in REELS:
    fid = conn.execute("select file_id from uploads where reel_id=?", (reel,)).fetchone()[0]
    items = [dict(r) for r in conn.execute("select * from reel_items where reel_id=? order by seq", (reel,))]
    dur = conn.execute("select duration from reels where id=?", (reel,)).fetchone()[0]
    text = SPEECH.format(count=len(items), lines=prompts.clip_lines(items))
    rid = gov.reserve("probe", f"speech:reel:{reel}", int(dur * 90) + 3000, 4000)
    r = client.respond([{"type": "input_file", "file_id": fid}, {"type": "input_text", "text": text}], max_output_tokens=4000, effort=prompts.EFFORT, schema=prompts.SCHEMA, schema_name=prompts.SCHEMA_NAME, cache_key="dailies-r%05d" % reel)
    c = gov.settle(rid, r["usage"], response_id=r["id"], latency=r["latency"]); u = r["usage"]; hits = (r["json"] or {}).get("hits", [])
    print(f"R{reel} {dur:.0f}s lines={len(hits)} in={u['input_tokens']} cached={u['input_tokens_details']['cached_tokens']} out={u['output_tokens']} ${c:.5f} {r['latency']:.1f}s {r['status']}")
    for h in hits[:9]: print(f"   {h['n']} {h['tc']} {h['text'][:120]}")
    if len(hits) > 9: print(f"   ... {len(hits)-9} more; last: {hits[-1]['tc']} {hits[-1]['text'][:90]}")
gov.close()
