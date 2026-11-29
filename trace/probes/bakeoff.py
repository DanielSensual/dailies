import json, os, sys, time
sys.path.insert(0, os.path.expanduser("~/Projects/dailies"))
from dailies import db
from dailies.meta import MetaClient, MetaError
from dailies.governor import Governor

WORK, OUT = sys.argv[1], sys.argv[2]
REELS = [int(x) for x in sys.argv[3].split(",")]
EFFORTS = sys.argv[4].split(",")
TAG = sys.argv[5] if len(sys.argv) > 5 else "v1"

KINDS = ["interview", "talking_head", "broll", "event", "performance", "drone", "vlog", "screen", "slate", "junk"]
QUALITY = ["dark", "overexposed", "shaky", "out_of_focus", "flat_log", "wind_noise", "clipped_audio", "accidental"]
tc = {"type": "string"}
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["clips"], "properties": {"clips": {"type": "array", "items": {
    "type": "object", "additionalProperties": False,
    "required": ["n", "kind", "summary", "setting", "people", "speech", "language", "quality", "moments", "quotes", "sounds", "text", "tags"],
    "properties": {
        "n": {"type": "integer"}, "kind": {"type": "string", "enum": KINDS}, "summary": {"type": "string"},
        "setting": {"type": "string"}, "people": {"type": "string"},
        "speech": {"type": "string", "enum": ["none", "some", "lots"]}, "language": {"type": "string"},
        "quality": {"type": "array", "items": {"type": "string", "enum": QUALITY}},
        "moments": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["tc", "what"], "properties": {"tc": tc, "what": {"type": "string"}}}},
        "quotes": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["tc", "text"], "properties": {"tc": tc, "text": {"type": "string"}}}},
        "sounds": {"type": "array", "items": {"type": "string"}}, "text": {"type": "array", "items": {"type": "string"}},
        "tags": {"type": "array", "items": {"type": "string"}}}}}}}

def mmss(t): t = int(round(t)); return "%02d:%02d" % (t // 60, t % 60)

def prompt(items):
    lines = "\n".join(f"{i['seq'] + 1}. {mmss(i['reel_start'])}-{mmss(i['reel_end'])}" for i in items)
    return f"""You are logging raw footage for a film editor. This video is a watch reel: {len(items)} camera clip(s) played back to back. A clock is burned into the top-left corner as R<reel number> MM:SS. The clips sit at these clock times:

{lines}

Watch and listen to the whole reel, then return one entry per clip, in the same order, with "n" set to the clip number above.

For each clip:
- kind: the best fit from the allowed list. "junk" means an accidental or unusable recording.
- summary: one plain sentence saying what happens in the clip.
- setting: where it is, in a few words.
- people: who is on camera, by role and clothing only. Never guess a name; use a name only if it is spoken or written on screen. Empty string if nobody.
- speech: none, some or lots. language: language codes of the speech such as "en" or "es" or "en+es"; empty string if none.
- quality: problems an editor should know about; empty list if the clip is fine.
- moments: things an editor would want to find later, about one per 20 seconds and at most 8 per clip. Each has "tc", the clock time when it starts as MM:SS, and "what" in at most 14 words.
- quotes: at most 6 spoken lines worth keeping per clip, word for word as you hear them, each with the clock time "tc" when the line starts. Only words you clearly hear.
- sounds: non-speech audio you hear, such as music, applause, laughter, wind, traffic.
- text: readable signs or on-screen text. Do not include the burned-in clock.
- tags: 3 to 8 lowercase search keywords.

Every "tc" must be a clock time read from the picture that falls inside that clip's range. Report only what you actually see and hear. If you are not sure, leave it out."""

conn = db.connect(WORK)
gov = Governor(WORK, cap_usd=0.25)
client = MetaClient()
uploads_path = os.path.join(OUT, "uploads.json")
uploads = json.load(open(uploads_path)) if os.path.exists(uploads_path) else {}
for rid in REELS:
    reel = dict(conn.execute("select * from reels where id=?", (rid,)).fetchone())
    items = [dict(r) for r in conn.execute("select * from reel_items where reel_id=? order by seq", (rid,))]
    if str(rid) not in uploads:
        t = time.time(); uploads[str(rid)] = client.upload(reel["path"]); json.dump(uploads, open(uploads_path, "w"))
        print(f"R{rid}: uploaded {reel['size']/1e6:.1f} MB in {time.time()-t:.1f}s -> {uploads[str(rid)]}")
    content = [{"type": "input_file", "file_id": uploads[str(rid)]}, {"type": "input_text", "text": prompt(items)}]
    for effort in EFFORTS:
        est = int(reel["duration"] * 90) + 3000
        res_id = gov.reserve("bakeoff", f"reel:{rid}:{effort}:{TAG}", est_input_tokens=est, max_output_tokens=8000)
        try:
            r = client.respond(content, max_output_tokens=8000, effort=effort, schema=SCHEMA, schema_name="reel_log", cache_key=f"dailies-bakeoff-r{rid}")
        except MetaError as e:
            gov.settle(res_id, None, status="failed" if not e.retryable else "unknown", error=f"HTTP {e.status} {e.body[:200]}")
            print(f"R{rid} {effort}: ERROR {e.status} {e.body[:300]}"); continue
        c = gov.settle(res_id, r["usage"], response_id=r["id"], latency=r["latency"])
        u = r["usage"]; clips = (r["json"] or {}).get("clips", [])
        json.dump({"reel": reel, "items": items, "effort": effort, "usage": u, "cost": c, "status": r["status"], "json": r["json"], "text": None if r["json"] else r["text"]}, open(os.path.join(OUT, f"r{rid}_{effort}_{TAG}.json"), "w"), indent=1)
        nm = sum(len(x["moments"]) for x in clips); nq = sum(len(x["quotes"]) for x in clips)
        print(f"R{rid} {effort:7s} {reel['duration']:6.1f}s items={len(items)} -> clips={len(clips)} moments={nm} quotes={nq} | in={u.get('input_tokens')} cached={(u.get('input_tokens_details') or {}).get('cached_tokens')} out={u.get('output_tokens')} reason={(u.get('output_tokens_details') or {}).get('reasoning_tokens')} ${c:.5f} {r['latency']:.1f}s {r['status']}")
s = gov.summary(); print("LEDGER", json.dumps({k: (round(v, 5) if isinstance(v, float) else v) for k, v in s.items() if k.endswith("_usd")}), "calls", s["total"]["calls"])
gov.close()
